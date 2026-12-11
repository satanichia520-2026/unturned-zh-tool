"""Shared visual theme, button helpers, and responsive FlowLayout."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QFrame, QLayout, QPushButton, QSizePolicy, QStyle, QWidget


APP_STYLESHEET = """
QWidget {
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
    color: #1e293b;
}

QMainWindow {
    background: #f1f5f9;
}

QStatusBar {
    background: #ffffff;
    border-top: 1px solid #e2e8f0;
    color: #475569;
    padding: 3px 10px;
}

QTabWidget::pane {
    border: 1px solid #dde3ec;
    border-radius: 8px;
    background: #f8fafc;
    top: -1px;
}

QTabBar::tab {
    background: transparent;
    color: #475569;
    padding: 9px 20px;
    margin-right: 4px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    font-weight: 500;
}

QTabBar::tab:hover {
    background: #e2e8f0;
    color: #0f172a;
}

QTabBar::tab:selected {
    background: #ffffff;
    color: #1d4ed8;
    border: 1px solid #dde3ec;
    border-bottom: 2px solid #2563eb;
    font-weight: 600;
}

QFrame#card {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
}

QFrame#bannerCard {
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    border-radius: 8px;
}

QFrame#reviewCard {
    background: #fffbeb;
    border: 1px solid #fde68a;
    border-radius: 8px;
}

QLabel#sectionTitle {
    font-size: 13px;
    font-weight: 600;
    color: #0f172a;
}

QLabel#mutedHint {
    color: #64748b;
    font-size: 12px;
}

QLabel#statusPill {
    background: #f1f5f9;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    padding: 6px 10px;
    color: #334155;
}

QPushButton {
    background: #ffffff;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 6px 13px;
    min-height: 20px;
    font-weight: 500;
}

QPushButton:hover {
    background: #f8fafc;
    border-color: #94a3b8;
}

QPushButton:pressed {
    background: #e2e8f0;
}

QPushButton:disabled {
    background: #f1f5f9;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[variant="primary"] {
    background: #2563eb;
    color: #ffffff;
    border: 1px solid #2563eb;
}

QPushButton[variant="primary"]:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}

QPushButton[variant="primary"]:pressed {
    background: #1e40af;
}

QPushButton[variant="danger"] {
    background: #fff1f2;
    color: #dc2626;
    border: 1px solid #fca5a5;
}

QPushButton[variant="danger"]:hover {
    background: #fee2e2;
    color: #b91c1c;
    border-color: #f87171;
}

QPushButton[variant="subtle"] {
    background: #f8fafc;
    color: #334155;
    border: 1px solid #e2e8f0;
    padding: 4px 10px;
}

QPushButton[variant="subtle"]:hover {
    background: #f1f5f9;
    border-color: #cbd5e1;
}

QToolButton {
    background: transparent;
    border: none;
    color: #334155;
    font-weight: 600;
    padding: 3px 4px;
}

QToolButton:hover {
    color: #1d4ed8;
}

QLineEdit, QComboBox, QPlainTextEdit {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: #bfdbfe;
    selection-color: #0f172a;
}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {
    border: 1px solid #2563eb;
}

QPlainTextEdit[readOnly="true"] {
    background: #f8fafc;
    color: #334155;
}

QComboBox::drop-down {
    border: none;
    width: 22px;
}

QTableWidget, QTreeWidget {
    background: #ffffff;
    alternate-background-color: #f8fafc;
    border: 1px solid #dde3ec;
    border-radius: 6px;
    gridline-color: #edf2f7;
    selection-background-color: #dbeafe;
    selection-color: #0f172a;
    outline: 0;
}

QTableWidget::item, QTreeWidget::item {
    padding: 4px 6px;
}

QTableWidget::item:selected, QTreeWidget::item:selected {
    background: #dbeafe;
    color: #0f172a;
}

QHeaderView::section {
    background: #f1f5f9;
    color: #334155;
    border: none;
    border-bottom: 1px solid #cbd5e1;
    border-right: 1px solid #e2e8f0;
    padding: 6px 8px;
    font-weight: 600;
}

QSplitter::handle {
    background: #e2e8f0;
    border-radius: 2px;
}

QSplitter::handle:horizontal {
    width: 5px;
    margin: 4px 2px;
}

QSplitter::handle:vertical {
    height: 5px;
    margin: 2px 4px;
}

QSplitter::handle:hover {
    background: #93c5fd;
}

QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 2px;
}

QScrollBar::handle:vertical {
    background: #cbd5e1;
    border-radius: 4px;
    min-height: 28px;
}

QScrollBar::handle:vertical:hover {
    background: #94a3b8;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    height: 0px;
    width: 0px;
}

QScrollBar:horizontal {
    background: transparent;
    height: 9px;
    margin: 2px;
}

QScrollBar::handle:horizontal {
    background: #cbd5e1;
    border-radius: 4px;
    min-width: 28px;
}

QScrollBar::handle:horizontal:hover {
    background: #94a3b8;
}
"""


def make_button(label: str, handler, *, variant: str | None = None, tooltip: str = "") -> QPushButton:
    button = QPushButton(label)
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
