"""Render the shared Puella Partner mark as a multi-resolution Windows icon."""
import struct

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def windows_icon(svg):
    """Store transparent PNG frames in a Windows ICO directory."""
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise ValueError("Invalid application icon")
    sizes = (16, 24, 32, 48, 64, 128, 256)
    header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    frames = bytearray()
    for size in sizes:
        image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as painter:
            renderer.render(painter)
        frame = QBuffer()
        if not frame.open(QIODevice.WriteOnly) or not image.save(frame, "PNG"):
            raise OSError("Icon rendering failed")
        offset = 6 + 16 * len(sizes) + len(frames)
        header.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, frame.size(), offset))
        frames.extend(frame.data())
    return header + frames
