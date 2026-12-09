"""Draws the Virtual Pit Wall icon (resources/icon.ico, plus icon.png for the window) with Qt.

A pit wall stand seen from the pit lane: a roof with the team stripe, a row of timing and telemetry
screens on the gantry, the desk, the concrete wall with its red and white band, and the lane.
Small sizes are drawn with less detail so they still read in the taskbar.

Run after changing the drawing:  ..\\.venv\\Scripts\\python.exe tools\\make_icon.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import struct

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from pitwall import paths
SIZES = [16, 24, 32, 48, 64, 128, 256]

TILE, TILE_EDGE = "#11161d", "#2a313b"
ROOF, ROOF_EDGE, STRIPE = "#323a45", "#46505d", "#4cc2ff"
POST, DESK, DESK_EDGE = "#262d36", "#5a6470", "#7b8693"
BEZEL, SCREEN = "#05070a", "#0d1a26"
WALL, WALL_SHADE, RED, WHITE = "#c9ced6", "#9aa2ad", "#e5484d", "#f2f4f7"
LANE, LINE = "#1c2128", "#e8edf2"
TRACE, GREEN, AMBER = "#4cc2ff", "#30a46c", "#f5a524"


def _rect(p, x, y, w, h, colour, r=0.0):
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(colour))
    if r:
        p.drawRoundedRect(QtCore.QRectF(x, y, w, h), r, r)
    else:
        p.drawRect(QtCore.QRectF(x, y, w, h))


def _screen(p, x, y, w, h, kind, detail):
    """One monitor: bezel, screen and what it shows."""
    _rect(p, x, y, w, h, BEZEL, 3 if detail else 0)
    b = 4 if detail else 2
    sx, sy, sw, sh = x + b, y + b, w - 2 * b, h - 2 * b
    _rect(p, sx, sy, sw, sh, SCREEN)
    if not detail:                                   # small sizes: a block of colour per screen
        _rect(p, sx, sy, sw, sh, {"trace": TRACE, "timing": GREEN, "bars": AMBER}[kind])
        return
    if kind == "trace":                              # a speed trace
        pen = QtGui.QPen(QtGui.QColor(TRACE), 4.0)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.NoBrush)
        pts = [(0.00, 0.75), (0.18, 0.25), (0.32, 0.30), (0.42, 0.80), (0.55, 0.70), (0.68, 0.20),
               (0.82, 0.35), (1.00, 0.60)]
        path = QtGui.QPainterPath(QtCore.QPointF(sx + 3 + pts[0][0] * (sw - 6), sy + 3 + pts[0][1] * (sh - 6)))
        for a, c in pts[1:]:
            path.lineTo(sx + 3 + a * (sw - 6), sy + 3 + c * (sh - 6))
        p.drawPath(path)
    elif kind == "timing":                           # timing lines, ours in green
        rows = 4
        for i in range(rows):
            ry = sy + 4 + i * (sh - 8) / rows
            col = GREEN if i == 1 else "#5d6b7a"
            _rect(p, sx + 4, ry + 1, sw * 0.22, (sh - 8) / rows - 4, col)
            _rect(p, sx + 8 + sw * 0.25, ry + 1, sw * 0.62 - 8, (sh - 8) / rows - 4, col)
    else:                                            # fuel and tyre bars
        n = 4
        bw = (sw - 8) / n
        for i, (hgt, col) in enumerate([(0.8, GREEN), (0.55, AMBER), (0.9, GREEN), (0.35, "#e5484d")]):
            bh = (sh - 8) * hgt
            _rect(p, sx + 4 + i * bw + 2, sy + sh - 4 - bh, bw - 4, bh, col)


def draw(size):
    img = QtGui.QImage(size, size, QtGui.QImage.Format_ARGB32)
    img.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.Antialiasing, size >= 48)
    p.scale(size / 256.0, size / 256.0)
    detail = size >= 48
    # the tile
    _rect(p, 4, 4, 248, 248, TILE_EDGE, 44)
    _rect(p, 8, 8, 240, 240, TILE, 40)
    clip = QtGui.QPainterPath()
    clip.addRoundedRect(QtCore.QRectF(8, 8, 240, 240), 40, 40)
    p.setClipPath(clip)
    # the lane and its white line
    _rect(p, 0, 212, 256, 44, LANE)
    _rect(p, 0, 228, 256, 6 if detail else 10, LINE)
    # roof, its stripe, and the posts
    _rect(p, 22, 34, 212, 30, ROOF, 6)
    if detail:
        _rect(p, 22, 34, 212, 6, ROOF_EDGE, 3)
    _rect(p, 22, 60, 212, 8 if detail else 12, STRIPE)
    for x in (34, 212):
        _rect(p, x, 66, 10, 80, POST)
    # the screens on the gantry
    if detail:
        _rect(p, 30, 74, 196, 6, POST)
        for i, kind in enumerate(("timing", "trace", "bars")):
            _screen(p, 34 + i * 64, 82, 60, 48, kind, True)
    else:
        for i, kind in enumerate(("timing", "trace")):
            _screen(p, 40 + i * 92, 78, 84, 58, kind, False)
    # the desk
    _rect(p, 22, 138, 212, 16, DESK, 4 if detail else 0)
    if detail:
        _rect(p, 22, 138, 212, 4, DESK_EDGE, 2)
    # the concrete wall and its red and white band
    _rect(p, 14, 156, 228, 56, WALL)
    if detail:
        _rect(p, 14, 202, 228, 10, WALL_SHADE)
    band_y, band_h = (166, 22) if detail else (162, 30)
    n = 8 if detail else 4
    w = 228 / n
    for i in range(n):
        _rect(p, 14 + i * w, band_y, w, band_h, RED if i % 2 == 0 else WHITE)
    p.end()
    return img


def _png(img):
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def write_ico(path, images):
    """An .ico holding PNG images (Windows Vista and later read these at every size)."""
    blobs = [(img.width(), _png(img)) for img in images]
    head = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    dirs, data = b"", b""
    for size, png in blobs:
        dim = 0 if size >= 256 else size
        dirs += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    with open(path, "wb") as f:
        f.write(head + dirs + data)


def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    images = [draw(s) for s in SIZES]
    write_ico(paths.resource("icon.ico"), images)
    images[-1].save(paths.resource("icon.png"))
    print("icon.ico and icon.png written")
    return app


if __name__ == "__main__":
    main()
