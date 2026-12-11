"""Generate a clean multi-resolution Windows .ico icon using PySide6 QPainter."""

from __future__ import annotations

import os
import struct
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication


def render_png(size: int) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    margin = size * 0.06
    rect = QRectF(margin, margin, size - 2 * margin, size - 2 * margin)
    radius = size * 0.22

    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#2563eb"))
    grad.setColorAt(1.0, QColor("#1d4ed8"))

    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    painter.fillPath(path, grad)

    border_pen = QPen(QColor(255, 255, 255, 55), max(1.0, size * 0.025))
    painter.setPen(border_pen)
    painter.drawPath(path)

    # Crisp centered character "汉"
    font = QFont("Microsoft YaHei", max(8, int(size * 0.50)))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(rect.adjusted(0, -size * 0.03, 0, 0), Qt.AlignmentFlag.AlignCenter, "汉")

    # Small corner accent tag "ZH" on larger sizes
    if size >= 48:
        badge_w = size * 0.34
        badge_h = size * 0.20
        badge_rect = QRectF(
            rect.right() - badge_w - size * 0.06,
            rect.bottom() - badge_h - size * 0.06,
            badge_w,
            badge_h,
        )
        badge_path = QPainterPath()
        badge_path.addRoundedRect(badge_rect, size * 0.06, size * 0.06)
        painter.fillPath(badge_path, QColor("#f59e0b"))
        small_font = QFont("Segoe UI", max(6, int(size * 0.11)))
        small_font.setBold(True)
        painter.setFont(small_font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "ZH")

    painter.end()

    buf = QByteArray()
    io = QBuffer(buf)
    io.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(io, "PNG")
    io.close()
    return bytes(buf)


def build_ico(output: Path) -> Path:
    app = QApplication.instance() or QApplication([])
    _ = app
    sizes = (16, 24, 32, 48, 64, 128, 256)
    pngs = [render_png(s) for s in sizes]

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)

    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    for size, data in zip(sizes, pngs):
        dim = 0 if size == 256 else size
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
        offset += len(data)

    with output.open("wb") as f:
        f.write(header)
        f.write(entries)
        for data in pngs:
            f.write(data)
    return output


if __name__ == "__main__":
    target = Path(__file__).with_name("app.ico")
    build_ico(target)
    print(f"Generated {target} ({target.stat().st_size} bytes)")
