"""Demo preview files: a frame model, a plan as SVG, a sheet as PNG and a schedule as PDF.

They are drawn here, in code, so the viewer has every kind of file to show before linking. Each one reads DEMO, and
none carries an engineering value: the grid and the sizes are arbitrary, like the rest of the demo data. When linked,
the servers export these files (docs/linking.md) and the interface only shows them.
"""

from __future__ import annotations

import struct
import zlib
from itertools import pairwise

from eng_ui.gateway import Segment

_X = (0.0, 6.0, 12.0, 18.0)  # demo grid, arbitrary
_Y = (0.0, 5.0, 10.0)
_Z = (0.0, 3.5, 7.0, 10.5)
CHANGED = {("B", "2"), ("C", "2")}  # the demo change set touches these columns
_LETTERS = "ABCD"


CHANGED_BEAM = "demo-B12-S2"  # grid line 2, from A to B, under the floor at 7.0 m


def frames(ratios: dict[str, float] | None = None) -> tuple[Segment, ...]:
    """Columns at every grid point and story, and beams along both grid directions at each floor. ``ratios`` gives a
    member's governing design ratio by its label, for the view that colors members by it."""
    found = ratios or {}
    out: list[Segment] = []
    for ix, x in enumerate(_X):
        for iy, y in enumerate(_Y):
            grid = (_LETTERS[ix], str(iy + 1))
            label = f"demo-C{grid[0]}{grid[1]}"
            for z0, z1 in pairwise(_Z):
                out.append(Segment((x, y, z0), (x, y, z1), "column", label, grid in CHANGED, found.get(label)))
    for story, z in enumerate(_Z[1:], 1):
        for iy, y in enumerate(_Y):
            for ix, (x0, x1) in enumerate(pairwise(_X)):
                label = f"demo-B{ix + 1}{ix + 2}-S{story}" if iy == 1 else ""
                out.append(
                    Segment(
                        (x0, y, z),
                        (x1, y, z),
                        "beam",
                        label,
                        label == CHANGED_BEAM,
                        found.get(label) if label else None,
                    )
                )
        for x in _X:
            out += [Segment((x, y0, z), (x, y1, z), "beam") for y0, y1 in pairwise(_Y)]
    return tuple(out)


def plan_svg() -> bytes:
    """A floor plan: grid lines with bubbles, columns as squares, the changed ones filled."""
    scale, pad = 30.0, 50.0
    width, height = _X[-1] * scale + 2 * pad, _Y[-1] * scale + 2 * pad
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:g} {height:g}" width="{width:g}" '
        f'height="{height:g}" font-family="sans-serif" font-size="12">',
        f'<rect width="{width:g}" height="{height:g}" fill="#ffffff"/>',
    ]
    for i, x in enumerate(_X):
        px = pad + x * scale
        parts.append(
            f'<line x1="{px:g}" y1="20" x2="{px:g}" y2="{height - 20:g}" stroke="#9aa4b2" stroke-dasharray="6 4"/>'
        )
        parts.append(f'<circle cx="{px:g}" cy="14" r="10" fill="#fff" stroke="#4b5563"/>')
        parts.append(f'<text x="{px:g}" y="18" text-anchor="middle">{_LETTERS[i]}</text>')
    for j, y in enumerate(_Y):
        py = pad + y * scale
        parts.append(
            f'<line x1="20" y1="{py:g}" x2="{width - 20:g}" y2="{py:g}" stroke="#9aa4b2" stroke-dasharray="6 4"/>'
        )
        parts.append(f'<circle cx="14" cy="{py:g}" r="10" fill="#fff" stroke="#4b5563"/>')
        parts.append(f'<text x="14" y="{py + 4:g}" text-anchor="middle">{j + 1}</text>')
    for i, x in enumerate(_X):
        for j, y in enumerate(_Y):
            changed = (_LETTERS[i], str(j + 1)) in CHANGED
            fill = "#e8590c" if changed else "#1f2937"
            parts.append(
                f'<rect x="{pad + x * scale - 6:g}" y="{pad + y * scale - 6:g}" width="12" height="12" fill="{fill}"/>'
            )
    parts.append(f'<text x="{width - 24:g}" y="{height - 6:g}" text-anchor="end" fill="#e8590c">DEMO</text>')
    parts.append("</svg>")
    return "".join(parts).encode()


def sheet_png(width: int = 240, height: int = 160) -> bytes:
    """A small sheet image: white paper, a border, and a grid, as a valid PNG."""
    rows = []
    for y in range(height):
        row = bytearray([0])  # filter type 0 for each scanline
        for x in range(width):
            border = x < 3 or y < 3 or x >= width - 3 or y >= height - 3
            grid = x % 40 == 0 or y % 40 == 0
            row += bytes((31, 41, 55)) if border else bytes((154, 164, 178)) if grid else bytes((255, 255, 255))
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + chunk(b"IEND", b"")
    )


def schedule_pdf() -> bytes:
    """A one-page PDF with a table outline and the word DEMO, with a correct cross-reference table."""
    lines = [f"50 {y} m 545 {y} l S" for y in range(700, 459, -40)]
    lines += [f"{x} 700 m {x} 460 l S" for x in (50, 200, 370, 545)]
    stream = ("1 w\n" + "\n".join(lines) + "\nBT /F1 28 Tf 50 740 Td (DEMO column schedule) Tj ET").encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
