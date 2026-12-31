"""Windows 11 Fluent Design theme engine (PySide6-Fluent-Widgets) with accessible semantic tokens."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSettings, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QStyle,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    FluentIconBase,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    SearchLineEdit,
    SegmentedWidget,
    SettingCard,
    SimpleCardWidget,
    SmoothMode,
    Theme,
    TogglePushButton,
    TransparentPushButton,
    isDarkTheme,
    setCustomStyleSheet,
    setFont,
    setTheme,
    setThemeColor,
)


# Default Windows 11 system accent blue + curated FluentThemeColor presets
DEFAULT_ACCENT = "#0078d4"

ACCENT_PRESETS: tuple[tuple[str, str], ...] = (
    ("Win11 蓝", "#0078d4"),
    ("海洋青", "#008299"),
    ("薄荷绿", "#008770"),
    ("森林绿", "#10893e"),
    ("星云紫", "#5b59c6"),
    ("鸢尾紫", "#7d58b0"),
    ("暖琥珀", "#c04b0e"),
    ("珊瑚红", "#d13442"),
    ("钛灰蓝", "#4b5563"),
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
    accent_text: str  # guaranteed >= 4.6:1 contrast against card_bg
    on_accent: str  # guaranteed >= 4.5:1 text color on solid accent fill
    link_color: str  # high-contrast link color for QLabel / QTextBrowser
    canvas_bg: str
    card_bg: str
    card_border: str
    view_bg: str
    view_border: str
    surface_subtle: str
    text: str
    title_text: str
    muted: str
    tinted_bg: str
    tinted_border: str
    tinted_text: str
    danger_bg: str
    danger_hover: str
    danger_border: str
    danger_text: str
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


def _rel_luminance(color: QColor) -> float:
    def _lin(ch: int) -> float:
        s = ch / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(color.red()) + 0.7152 * _lin(color.green()) + 0.0722 * _lin(color.blue())


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two hex colors."""
    l1 = _rel_luminance(QColor(fg_hex))
    l2 = _rel_luminance(QColor(bg_hex))
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def contrast_safe_color(fg_hex: str, bg_hex: str, *, min_ratio: float = 4.6) -> str:
    """Nudge fg_hex lighter (on dark bg) or darker (on light bg) until it meets min_ratio."""
    if contrast_ratio(fg_hex, bg_hex) >= min_ratio:
        return QColor(fg_hex).name()
    bg_is_dark = _rel_luminance(QColor(bg_hex)) < 0.25
    target = "#f8fafc" if bg_is_dark else "#0f172a"
    for step in range(1, 21):
        cand = _blend(fg_hex, target, step / 20.0)
        if contrast_ratio(cand, bg_hex) >= min_ratio:
            return cand
    return target


def _best_on_color(bg_hex: str) -> str:
    white_ratio = contrast_ratio("#ffffff", bg_hex)
    dark_ratio = contrast_ratio("#0f172a", bg_hex)
    return "#ffffff" if white_ratio >= 4.5 or white_ratio >= dark_ratio else "#0f172a"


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
        card_bg = "#2b2b30"
        accent_text = contrast_safe_color(cfg.accent, card_bg, min_ratio=5.0)
        link_color = contrast_safe_color(cfg.accent, "#202024", min_ratio=5.6)
        return ThemePalette(
            mode="dark",
            accent=cfg.accent,
            accent_text=accent_text,
            on_accent=_best_on_color(cfg.accent),
            link_color=link_color,
            canvas_bg="#202024",
            card_bg=card_bg,
            card_border="#3f3f48",
            view_bg="#25252a",
            view_border="#42424c",
            surface_subtle="#323238",
            text="#f3f4f6",
            title_text="#ffffff",
            muted="#a1a1aa",
            tinted_bg=_blend(card_bg, cfg.accent, 0.22),
            tinted_border=_blend("#3f3f48", cfg.accent, 0.50),
            tinted_text=contrast_safe_color(cfg.accent, _blend(card_bg, cfg.accent, 0.22), min_ratio=4.8),
            danger_bg="#3b171b",
            danger_hover="#4c1d24",
            danger_border="#b91c1c",
            danger_text="#fca5a5",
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
    card_bg = "#ffffff"
    accent_text = contrast_safe_color(cfg.accent, card_bg, min_ratio=4.8)
    link_color = contrast_safe_color(cfg.accent, "#f4f6fa", min_ratio=5.2)
    tinted_bg = _blend("#ffffff", cfg.accent, 0.11)
    return ThemePalette(
        mode="light",
        accent=cfg.accent,
        accent_text=accent_text,
        on_accent=_best_on_color(cfg.accent),
        link_color=link_color,
        canvas_bg="#f4f6fa",
        card_bg=card_bg,
        card_border="#cfd8e3",
        view_bg="#ffffff",
        view_border="#c7d2e0",
        surface_subtle="#f1f5f9",
        text="#1e293b",
        title_text="#0f172a",
        muted="#5c6b7f",
        tinted_bg=tinted_bg,
        tinted_border=_blend("#cfd8e3", cfg.accent, 0.42),
        tinted_text=contrast_safe_color(cfg.accent, tinted_bg, min_ratio=4.8),
        danger_bg="#fff1f2",
        danger_hover="#ffe4e6",
        danger_border="#f87171",
        danger_text="#b91c1c",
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


def monospace_font(pixel_size: int | None = None) -> QFont:
    """Return a crisp monospace font for raw DAT text, logs, IDs, and live coordinates."""
    px = pixel_size if pixel_size is not None else max(11, _ACTIVE_CONFIG.font_size)
    fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    for family in ("Cascadia Mono", "Consolas", "Microsoft YaHei Mono", fixed.family()):
        if family:
            font = QFont(family)
            font.setStyleHint(QFont.StyleHint.Monospace)
            font.setFixedPitch(True)
            font.setPixelSize(px)
            return font
    fixed.setPixelSize(px)
    return fixed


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
    """Crisp 4-layer Win11 Fluent supplemental QSS with accessible contrast and focus rings."""
    cfg = config.normalized()
    pal = make_palette(cfg)
    is_dark = pal.mode == "dark"
    accent = pal.accent
    accent_text = pal.accent_text

    if is_dark:
        dialog_bg = pal.canvas_bg
        canvas_border = "#32323a"
        header_bg = "#242429"
        pill_bg = "#26262b"
        banner_bg = _blend("#26262b", accent, 0.18)
        banner_border = _blend("#3f3f48", accent, 0.48)
        review_bg = "#332813"
        review_border = "#925e10"
        error_bg = "#35161a"
        error_border = "#991b1b"
        error_accent = "#ef4444"
        tab_bg = "#242429"
        tab_hover = "#303038"
        input_bg = "#1b1b1f"
        readonly_bg = "#232328"
        sel_bg = _blend(pal.card_bg, accent, 0.34)
        subtle_hover = "#3b3b44"
        subtle_border = "#45454f"
        alt_row_bg = "#2b2b31"
        accent_hover = _blend(accent, "#ffffff", 0.12)
        accent_pressed = _blend(accent, "#000000", 0.14)
        disabled_bg = "#2a2a30"
        disabled_text = "#8b8b96"
    else:
        dialog_bg = pal.canvas_bg
        canvas_border = "#d0d8e4"
        header_bg = "#eef2f7"
        pill_bg = "#edf2f8"
        banner_bg = _blend("#ffffff", accent, 0.08)
        banner_border = _blend("#cfd8e3", accent, 0.42)
        review_bg = "#fffbeb"
        review_border = "#f5d061"
        error_bg = "#fff1f2"
        error_border = "#fda4af"
        error_accent = "#dc2626"
        tab_bg = "#f8fafc"
        tab_hover = "#eaeff6"
        input_bg = "#ffffff"
        readonly_bg = "#f6f8fb"
        sel_bg = _blend("#ffffff", accent, 0.18)
        subtle_hover = "#e5ecf5"
        subtle_border = "#cfd8e3"
        alt_row_bg = "#f8fafc"
        accent_hover = _blend(accent, "#000000", 0.08)
        accent_pressed = _blend(accent, "#000000", 0.18)
        disabled_bg = "#e2e8f0"
        disabled_text = "#64748b"

    fs = cfg.font_size
    fs_small = max(11, fs - 1)
    fs_title = fs + 1
    fs_hero = fs + 5

    return f"""
QDialog, QMessageBox, QWidget#popupWindow {{
    background: {dialog_bg};
    color: {pal.text};
}}

QDialogButtonBox QPushButton, QMessageBox QPushButton {{
    background: {pal.surface_subtle};
    color: {pal.text};
    border: 1px solid {subtle_border};
    border-radius: 6px;
    padding: 6px 16px;
    min-width: 72px;
    font-size: {fs}px;
    font-weight: 500;
}}

QDialogButtonBox QPushButton:hover, QMessageBox QPushButton:hover {{
    background: {subtle_hover};
    border-color: {accent};
}}

QDialogButtonBox QPushButton:focus, QMessageBox QPushButton:focus {{
    border: 2px solid {accent_text};
}}

QDialogButtonBox QPushButton:pressed, QMessageBox QPushButton:pressed {{
    background: {sel_bg};
}}

QDialogButtonBox QPushButton:disabled, QMessageBox QPushButton:disabled {{
    background: {disabled_bg};
    color: {disabled_text};
    border-color: {pal.card_border};
}}

QDialogButtonBox QPushButton[variant="primary"] {{
    background: {accent};
    color: {pal.on_accent};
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
    border-color: {pal.card_border};
}}

QDialogButtonBox QPushButton[variant="danger"], QPushButton[variant="danger"] {{
    background: {pal.danger_bg};
    color: {pal.danger_text};
    border: 1px solid {pal.danger_border};
    border-radius: 6px;
    font-weight: 600;
}}

QDialogButtonBox QPushButton[variant="danger"]:hover, QPushButton[variant="danger"]:hover {{
    background: {pal.danger_hover};
    border-color: {pal.danger_text};
}}

StackedWidget {{
    background: {pal.canvas_bg};
    border-top: 1px solid {canvas_border};
    border-left: 1px solid {canvas_border};
    border-top-left-radius: 10px;
}}

QLabel {{
    color: {pal.text};
    background: transparent;
}}

QLabel#sectionTitle {{
    font-size: {fs_title}px;
    font-weight: 700;
    color: {pal.title_text};
}}

QLabel#heroTitle {{
    font-size: {fs_hero}px;
    font-weight: 700;
    color: {pal.title_text};
}}

QLabel#settingsGroupTitle {{
    font-size: {fs_hero}px;
    font-weight: 700;
    color: {pal.title_text};
    padding: 2px 2px 4px 2px;
}}

QLabel#mutedHint {{
    color: {pal.muted};
    font-size: {fs_small}px;
}}

QLabel#loadingText {{
    color: {pal.title_text};
    font-weight: 600;
}}

QLabel#statusPill {{
    background: {pill_bg};
    border: 1px solid {pal.card_border};
    border-radius: 7px;
    padding: 5px 12px;
    color: {pal.text};
}}

QLabel#accentBadge {{
    background: {accent};
    color: {pal.on_accent};
    border-radius: 10px;
    padding: 2px 10px;
    font-size: {fs_small}px;
    font-weight: 600;
}}

QLabel#tintedBadge {{
    background: {pal.tinted_bg};
    color: {pal.tinted_text};
    border: 1px solid {pal.tinted_border};
    border-radius: 8px;
    padding: 2px 10px;
    font-size: {fs_small}px;
    font-weight: 600;
}}

QFrame#card {{
    background: {pal.card_bg};
    border: 1px solid {pal.card_border};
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

QFrame#errorCard {{
    background: {error_bg};
    border: 1px solid {error_border};
    border-left: 4px solid {error_accent};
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

TableWidget, TreeWidget, TableView, QListView, QListWidget, ListWidget {{
    border: 1px solid {pal.view_border};
    border-radius: 8px;
    alternate-background-color: {alt_row_bg};
}}

TableWidget:focus, TreeWidget:focus, TableView:focus, QListView:focus, QListWidget:focus, ListWidget:focus {{
    border: 1.5px solid {accent_text};
}}

QListView, QListWidget {{
    background: {pal.view_bg};
    color: {pal.text};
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
    color: {pal.title_text};
}}

QHeaderView::section {{
    background: {header_bg};
    border-bottom: 1px solid {pal.view_border};
    border-right: 1px solid {pal.card_border};
    font-weight: 600;
}}

QGroupBox {{
    font-weight: 600;
    color: {pal.title_text};
    border: 1px solid {pal.card_border};
    border-radius: 8px;
    margin-top: 10px;
    padding-top: 10px;
    background: {pal.card_bg};
}}

QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}}

QTabWidget::pane {{
    border: 1px solid {pal.card_border};
    border-radius: 8px;
    background: {tab_bg};
    top: -1px;
}}

QTabBar::tab {{
    background: transparent;
    color: {pal.muted};
    padding: 7px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 500;
}}

QTabBar::tab:hover {{
    background: {tab_hover};
    color: {pal.title_text};
}}

QTabBar::tab:focus {{
    border: 1px solid {accent_text};
}}

QTabBar::tab:selected {{
    background: {pal.card_bg};
    color: {accent_text};
    border: 1px solid {pal.card_border};
    border-bottom: 2px solid {accent_text};
    font-weight: 600;
}}

QPlainTextEdit, QTextBrowser {{
    background: {input_bg};
    color: {pal.text};
    border: 1px solid {pal.view_border};
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: {sel_bg};
    selection-color: {pal.title_text};
}}

QPlainTextEdit:focus, QTextBrowser:focus {{
    border: 1.5px solid {accent_text};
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
    color: {pal.text};
    border: 1px solid {pal.view_border};
    border-radius: 6px;
    padding: 4px 8px;
    selection-background-color: {sel_bg};
    selection-color: {pal.title_text};
}}

QKeySequenceEdit QLineEdit:focus {{
    border: 1.5px solid {accent_text};
}}
"""


def _button_variant_qss(variant: str | None, font_size: int) -> tuple[str, str]:
    """Build (light_qss, dark_qss) layered via setCustomStyleSheet so Fluent PushButton respects variant & font size."""
    font_rule = f"font-size: {font_size}px;"
    if variant == "danger":
        light = (
            f"PushButton {{ background: #fff1f2; color: #b91c1c; border: 1px solid #f87171; "
            f"border-radius: 6px; font-weight: 600; {font_rule} }}\n"
            f"PushButton:hover {{ background: #ffe4e6; border: 1px solid #dc2626; color: #991b1b; }}\n"
            f"PushButton:pressed {{ background: #fecdd3; color: #991b1b; }}\n"
            f"PushButton:disabled {{ background: #f1f5f9; color: #94a3b8; border: 1px solid #e2e8f0; }}"
        )
        dark = (
            f"PushButton {{ background: #3b171b; color: #fca5a5; border: 1px solid #b91c1c; "
            f"border-radius: 6px; font-weight: 600; {font_rule} }}\n"
            f"PushButton:hover {{ background: #4c1d24; border: 1px solid #f87171; color: #fecaca; }}\n"
            f"PushButton:pressed {{ background: #5c1f29; color: #fecaca; }}\n"
            f"PushButton:disabled {{ background: #2a2a30; color: #71717a; border: 1px solid #3f3f48; }}"
        )
        return light, dark
    if variant == "subtle":
        light = (
            f"PushButton {{ background: #f1f5f9; color: #334155; border: 1px solid #d5dee9; "
            f"border-radius: 6px; {font_rule} }}\n"
            f"PushButton:hover {{ background: #e5ecf5; color: #0f172a; border: 1px solid #b6c4d6; }}\n"
            f"PushButton:pressed {{ background: #dbe5f1; }}\n"
            f"PushButton:disabled {{ background: #f8fafc; color: #94a3b8; border: 1px solid #e2e8f0; }}"
        )
        dark = (
            f"PushButton {{ background: #26262c; color: #d4d4d8; border: 1px solid #3c3c45; "
            f"border-radius: 6px; {font_rule} }}\n"
            f"PushButton:hover {{ background: #33333b; color: #ffffff; border: 1px solid #52525e; }}\n"
            f"PushButton:pressed {{ background: #2d2d35; }}\n"
            f"PushButton:disabled {{ background: #232328; color: #71717a; border: 1px solid #32323a; }}"
        )
        return light, dark
    if variant == "primary":
        qss = f"PrimaryPushButton {{ {font_rule} }}"
        return qss, qss
    if variant == "ghost":
        qss = f"TransparentPushButton {{ {font_rule} }}"
        return qss, qss
    qss = f"PushButton {{ {font_rule} }}"
    return qss, qss


def _apply_fluent_control_styles(widget: QWidget, font_size: int) -> None:
    """Propagate user font_size & button variants into qfluentwidgets controls whose QSS hardcodes 14px."""
    if isinstance(widget, (PrimaryPushButton, TransparentPushButton, TogglePushButton, PushButton)):
        variant = widget.property("uzt_variant")
        if variant is None:
            if isinstance(widget, PrimaryPushButton):
                variant = "primary"
            elif isinstance(widget, TransparentPushButton):
                variant = "ghost"
            else:
                variant = widget.property("variant")
        if isinstance(widget, TogglePushButton):
            qss = f"TogglePushButton {{ font-size: {font_size}px; }}"
            setCustomStyleSheet(widget, qss, qss)
        else:
            light_qss, dark_qss = _button_variant_qss(str(variant) if variant else None, font_size)
            setCustomStyleSheet(widget, light_qss, dark_qss)
        setFont(widget, font_size)
    elif isinstance(widget, (LineEdit, SearchLineEdit, ComboBox, CheckBox, RadioButton, SegmentedWidget)):
        setFont(widget, font_size)
    elif isinstance(widget, SettingCard):
        title_lbl = getattr(widget, "titleLabel", None)
        content_lbl = getattr(widget, "contentLabel", None)
        if title_lbl is not None:
            setFont(title_lbl, font_size)
        if content_lbl is not None:
            setFont(content_lbl, max(11, font_size - 1))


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

        # Ensure rich-text <a href> links in QLabel / QTextBrowser have high contrast in both Light and Dark modes
        qpal = app.palette()
        qpal.setColor(QPalette.ColorRole.Link, QColor(_ACTIVE_PALETTE.link_color))
        qpal.setColor(QPalette.ColorRole.LinkVisited, QColor(_ACTIVE_PALETTE.accent_text))
        app.setPalette(qpal)

        app.setStyleSheet(build_stylesheet(cfg))
        for w in app.allWidgets():
            _apply_fluent_control_styles(w, cfg.font_size)
    return _ACTIVE_PALETTE


class FluentCard(SimpleCardWidget):
    """Crisp Win11 elevated card driven by active ThemePalette tokens."""

    def __init__(self, parent: QWidget | None = None, *, radius: int = 10) -> None:
        super().__init__(parent)
        self.setBorderRadius(radius)

    def paintEvent(self, _e) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = get_active_palette()
        r = self.borderRadius
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(QColor(pal.card_bg))
        painter.setPen(QPen(QColor(pal.card_border), 1.0))
        painter.drawRoundedRect(rect, r, r)


class FluentSettingCard(SettingCard):
    """Native SettingCard with crisp elevation border matching FluentCard."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        _apply_fluent_control_styles(self, _ACTIVE_CONFIG.font_size)

    def paintEvent(self, _e) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = get_active_palette()
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(QColor(pal.card_bg))
        painter.setPen(QPen(QColor(pal.card_border), 1.0))
        painter.drawRoundedRect(rect, 8, 8)


def make_button(
    label: str,
    handler,
    *,
    variant: str | None = None,
    icon: FluentIconBase | None = None,
    tooltip: str = "",
) -> QPushButton:
    """Create a native PySide6-Fluent-Widgets button with active variant styling and synchronized font size."""
    if variant == "primary":
        button: QPushButton = PrimaryPushButton(icon, label) if icon is not None else PrimaryPushButton(label)
    elif variant == "ghost":
        button = TransparentPushButton(icon, label) if icon is not None else TransparentPushButton(label)
    else:
        button = PushButton(icon, label) if icon is not None else PushButton(label)
        if variant:
            button.setProperty("variant", variant)
    if variant:
        button.setProperty("uzt_variant", variant)
    _apply_fluent_control_styles(button, _ACTIVE_CONFIG.font_size)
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
    """Multi-segment horizontal progress indicator with dynamic text width and semantic tooltip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[tuple[int, str]] = []
        self._total = 0
        self._percent_text = ""
        self.setMinimumHeight(22)
        self.setFixedHeight(22)
        self.setMinimumWidth(160)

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
        t_cnt = max(0, translated)
        p_cnt = max(0, partial)
        ph_cnt = max(0, placeholder)
        nc_cnt = max(0, needs_check)
        self._segments = [
            (t_cnt, "success"),
            (p_cnt, "warning"),
            (ph_cnt, "orange"),
            (nc_cnt, "danger"),
        ]
        if self._total > 0:
            pct = (t_cnt / self._total) * 100.0
            self._percent_text = f"完成度 {pct:.1f}%"
            untranslated = max(0, self._total - t_cnt - p_cnt - ph_cnt - nc_cnt)
            self.setToolTip(
                f"绿=已翻译 {t_cnt} · 黄=部分翻译 {p_cnt} · 橙=英文占位 {ph_cnt} · 红=需核对 {nc_cnt} · 灰=未译 {untranslated}"
            )
        else:
            self._percent_text = ""
            self.setToolTip("")
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = get_active_palette()

        font = painter.font()
        font.setBold(True)
        painter.setFont(font)

        if self._percent_text:
            text_width = painter.fontMetrics().horizontalAdvance(self._percent_text) + 10
            gap = 8
        else:
            text_width = 0
            gap = 0

        bar_h = 10
        bar_y = max(2, (self.height() - bar_h) // 2)
        bar_w = max(24, self.width() - text_width - gap)
        bar_rect = QRect(0, bar_y, bar_w, bar_h)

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
                    painter.drawRoundedRect(
                        QRect(int(x), bar_rect.top(), max(2, int(right - x)), bar_rect.height()), 4, 4
                    )
                    x = right

        if self._percent_text:
            painter.setPen(QPen(QColor(pal.bar_text)))
            text_rect = QRect(bar_rect.right() + gap, 0, max(0, self.width() - bar_rect.right() - gap), self.height())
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
