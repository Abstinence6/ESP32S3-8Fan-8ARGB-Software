"""FanARGB brand icon: one SVG for Qt, tray and Windows EXE resources."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import sys

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer


ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
ASSET = Path(__file__).resolve().parent / "assets" / "fanargb.svg"


def _render(renderer: QSvgRenderer, size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
    finally:
        painter.end()
    return image


def application_icon() -> QIcon:
    """Works from source and from the onefile extraction directory."""
    icon = QIcon()
    renderer = QSvgRenderer(str(ASSET))
    if renderer.isValid():
        for size in ICON_SIZES:
            icon.addPixmap(QPixmap.fromImage(_render(renderer, size)))
    return icon


def build_ico(output: Path) -> None:
    """Write a multi-resolution Windows ICO using lossless PNG entries."""
    renderer = QSvgRenderer(str(ASSET))
    if not renderer.isValid():
        raise ValueError(f"Invalid FanARGB SVG: {ASSET}")
    frames = []
    for size in ICON_SIZES:
        buffer = QBuffer()
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError("Cannot open icon frame buffer")
        if not _render(renderer, size).save(buffer, "PNG"):
            raise OSError(f"Cannot render {size}px icon")
        frames.append(bytes(buffer.data()))
        buffer.close()

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = len(header) + 16 * len(frames)
    entries = []
    for size, frame in zip(ICON_SIZES, frames):
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256,
                                   0, 0, 1, 32, len(frame), offset))
        offset += len(frame)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(header + b"".join(entries) + b"".join(frames))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python pc_app/app_icon.py <output.ico>")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QGuiApplication([])
    build_ico(Path(sys.argv[1]))
