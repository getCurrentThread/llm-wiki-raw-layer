# -*- coding: utf-8 -*-
"""The viewer's mark (static/icon.svg) as a Windows icon: for the app's icon (image) and for llm-wiki.exe (file).
Windows draws no SVG, and the standard library no picture, so this draws the shapes that file has: one rounded rect,
straight lines and circles."""
import math
import re
import struct
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

SVG = Path(__file__).with_name("static") / "icon.svg"
SIZES = (16, 20, 24, 32, 40, 48, 64, 256)       # what Windows asks for at 100 to 250 percent


def _shapes():
    """The side of the drawing, and [(distance(x, y) to the edge, negative inside; colour)] from back to front."""
    svg = ET.fromstring(SVG.read_text(encoding="utf-8"))
    side, out = float(svg.get("viewBox").split()[2]), []
    for node in svg:
        def number(name, node=node):
            return float(node.get(name))
        colour = bytes.fromhex((node.get("stroke") or node.get("fill"))[1:])
        match node.tag.rpartition("}")[2]:
            case "rect":
                out.append((_rounded(number("width") / 2, number("height") / 2, number("rx")), colour))
            case "circle":
                out.append((_line(*[number("cx"), number("cy")] * 2, number("r")), colour))
            case "path":
                ends = re.findall(r"M([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+)", node.get("d"))
                out += [(_line(*map(float, line), number("stroke-width") / 2), colour) for line in ends]
    return side, out


def _rounded(a, b, r):
    """The rectangle from (0, 0) to (2a, 2b)."""
    def distance(x, y):
        x, y = abs(x - a) - a + r, abs(y - b) - b + r
        return math.hypot(max(x, 0), max(y, 0)) + min(max(x, y), 0) - r
    return distance


def _line(x1, y1, x2, y2, r):
    """Everything nearer than r to the line; a circle is a line of no length."""
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy

    def distance(x, y):
        t = min(max(((x - x1) * dx + (y - y1) * dy) / length, 0), 1) if length else 0
        return math.hypot(x - x1 - t * dx, y - y1 - t * dy) - r
    return distance


def _rows(size):
    """The picture's rows from the top, each `size` pixels of R, G, B, A."""
    side, shapes = _shapes()
    for row in range(size):
        out = bytearray()
        for column in range(size):
            x, y = (column + .5) * side / size, (row + .5) * side / size
            colour, alpha = shapes[0][1], 0
            for distance, over in shapes:
                part = min(max(.5 - distance(x, y) * size / side, 0), 1)        # how much of the pixel is inside
                colour, alpha = [a + (b - a) * part for a, b in zip(colour, over)], max(alpha, part)
            out += bytes(round(c) for c in (*colour, alpha * 255))
        yield out


def image(size):
    """The bitmap of an icon resource (CreateIconFromResourceEx): a header, B, G, R, A from the bottom row, no mask."""
    rows = [bytes(row[i + j] for i in range(0, len(row), 4) for j in (2, 1, 0, 3)) for row in _rows(size)]
    mask = bytes((size + 31) // 32 * 4 * size)
    return struct.pack("<3I2H6I", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0) + b"".join(rows[::-1]) + mask


def _png(size):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", size, size, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in _rows(size)), 9)) + chunk(b"IEND", b"")


def file():
    """The .ico with every size; the largest as PNG, which is a hundredth of its bitmap."""
    images = [_png(size) if size == 256 else image(size) for size in SIZES]
    at, entries = 6 + 16 * len(SIZES), b""
    for size, data in zip(SIZES, images):
        entries += struct.pack("<4B2H2I", size % 256, size % 256, 0, 0, 1, 32, len(data), at)
        at += len(data)
    return struct.pack("<3H", 0, 1, len(SIZES)) + entries + b"".join(images)
