"""Generate assets/icon.ico (PNG-compressed multi-size ICO). Run: python tools/make_icon.py"""
import os
import struct
import sys

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath

SIZES = [16, 32, 48, 64, 128, 256]


def draw(n: int) -> QImage:
    img = QImage(n, n, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, n, n)
    g.setColorAt(0, QColor("#9A8CFF"))
    g.setColorAt(1, QColor("#5B49E6"))
    p.setBrush(QBrush(g))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(0, 0, n, n), n * 0.22, n * 0.22)
    p.setBrush(QColor("white"))
    tri = QPainterPath()  # play triangle
    tri.moveTo(n * 0.36, n * 0.22)
    tri.lineTo(n * 0.36, n * 0.58)
    tri.lineTo(n * 0.68, n * 0.40)
    tri.closeSubpath()
    p.drawPath(tri)
    p.setBrush(QColor(255, 255, 255, 235))  # lyric lines
    p.drawRoundedRect(QRectF(n * 0.2, n * 0.68, n * 0.6, n * 0.07), n * 0.035, n * 0.035)
    p.setBrush(QColor(255, 255, 255, 150))
    p.drawRoundedRect(QRectF(n * 0.28, n * 0.8, n * 0.44, n * 0.07), n * 0.035, n * 0.035)
    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def main():
    QGuiApplication(sys.argv)
    blobs = [png_bytes(draw(n)) for n in SIZES]
    out = bytearray(struct.pack("<HHH", 0, 1, len(SIZES)))
    offset = 6 + 16 * len(SIZES)
    for n, b in zip(SIZES, blobs):
        out += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(b), offset)
        offset += len(b)
    for b in blobs:
        out += b
    dest = os.path.join(os.path.dirname(__file__), "..", "assets", "icon.ico")
    with open(dest, "wb") as f:
        f.write(out)
    print("wrote", os.path.normpath(dest), len(out), "bytes")


if __name__ == "__main__":
    main()
