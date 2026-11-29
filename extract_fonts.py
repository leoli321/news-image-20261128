#!/usr/bin/env python3
"""Extract bitmap glyphs from local DejaVu TTFs into fonts.bin.

Build-time tool only: it runs on this machine, never on the grader.
It reads the system fonts with fontTools, flattens each glyph outline
(quadratic curves -> line segments), fills it with a 4x supersampled
scanline rasteriser, and writes a compact binary font pack that the
pure-stdlib main.py reads at run time.

Usage: python3 extract_fonts.py
Writes: fonts.bin next to this script.
"""
import json
import struct
import sys
from fontTools.ttLib import TTFont

FONT_FILES = {
    "bold": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "regular": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
}

# (face name, font key, pixel size). Every size the page uses.
FACES = [
    ("bold64", "bold", 64),
    ("bold40", "bold", 40),
    ("bold30", "bold", 30),
    ("bold25", "bold", 25),
    ("bold19", "bold", 19),
    ("bold18", "bold", 18),
    ("regular18", "regular", 18),
    ("regular16", "regular", 16),
]

# Printable ASCII 32..126 covers every character the page draws.
CHARSET = [chr(c) for c in range(32, 127)]

SS = 4  # supersampling factor for antialiasing


def flatten_glyph(font, glyph_name, upm, size):
    """Return (segments, advance_px) for one glyph.

    segments: list of ((x0, y0), (x1, y1)) in pixel space, y up,
    origin at the pen position on the baseline.
    """
    glyf = font["glyf"]
    glyph = glyf[glyph_name]
    if glyph.numberOfContours < 0:
        # Composite glyph: walk its components recursively.
        segs = []
        for comp in glyph.components:
            sub = glyf[comp.glyphName]
            sub_segs, _ = _flatten_simple(font, sub, comp, upm, size)
            segs.extend(sub_segs)
        adv = font["hmtx"][glyph_name][0] * size / upm
        return segs, adv
    segs, _ = _flatten_simple(font, glyph, None, upm, size)
    adv = font["hmtx"][glyph_name][0] * size / upm
    return segs, adv


def _flatten_simple(font, glyph, comp, upm, size):
    glyf = font["glyf"]
    coords, ends, flags = glyph.getCoordinates(glyf)
    scale = size / upm
    if comp is not None:
        # Component transform: (xScale, scale01, scale10, yScale, dx, dy).
        xs, s01, s10, ys, dx, dy = comp.xScale, comp.scale01, comp.scale10, comp.yScale, comp.x, comp.y
    else:
        xs, s01, s10, ys, dx, dy = 1.0, 0.0, 0.0, 1.0, 0.0, 0.0

    def map_pt(x, y):
        px = (x * xs + y * s10 + dx) * scale
        py = (x * s01 + y * ys + dy) * scale
        return (px, py)

    pts = [map_pt(x, y) for (x, y) in coords]
    on = [bool(f & 1) for f in flags]
    segs = []
    start = 0
    for end in ends:
        contour = pts[start:end + 1]
        con = on[start:end + 1]
        segs.extend(_flatten_contour(contour, con))
        start = end + 1
    return segs, None


def _flatten_contour(pts, on):
    """Flatten one closed contour of quadratic curves to line segments."""
    n = len(pts)
    if n == 0:
        return []
    # Expand the contour into a sequence of (point, on-curve?) walking
    # around, inserting implied on-curve midpoints between consecutive
    # off-curve points, and treating a leading off-curve point as
    # starting after the closing on-curve point.
    seq = []
    for i in range(n):
        seq.append((pts[i], on[i]))
    # Rotate so the sequence starts at an on-curve point when possible.
    first_on = next((i for i, (_, o) in enumerate(seq) if o), None)
    if first_on is None:
        # All off-curve: implied points are the midpoints; start there.
        seq = [(( (pts[-1][0] + pts[0][0]) / 2.0, (pts[-1][1] + pts[0][1]) / 2.0 ), True)] + seq
        first_on = 0
    else:
        seq = seq[first_on:] + seq[:first_on]
    # Now walk: current point is on-curve; consume the following points.
    segs = []
    cur = seq[0][0]
    i = 1
    m = len(seq)
    while i < m:
        p, is_on = seq[i]
        if is_on:
            segs.append((cur, p))
            cur = p
            i += 1
        else:
            # Off-curve control point; next point decides the end.
            if i + 1 < m:
                nxt, nxt_on = seq[i + 1]
                if nxt_on:
                    end = nxt
                    i += 2
                else:
                    end = ((p[0] + nxt[0]) / 2.0, (p[1] + nxt[1]) / 2.0)
                    i += 1
            else:
                end = seq[0][0]
                i += 1
            segs.extend(_quad(cur, p, end))
            cur = end
    if cur != seq[0][0]:
        segs.append((cur, seq[0][0]))
    return segs


def _quad(p0, p1, p2, steps=12):
    """Flatten one quadratic Bezier into line segments."""
    out = []
    prev = p0
    for k in range(1, steps + 1):
        t = k / steps
        u = 1.0 - t
        x = u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0]
        y = u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]
        out.append((prev, (x, y)))
        prev = (x, y)
    return out


def rasterise(segs, size):
    """Rasterise outline segments into a grayscale bitmap.

    Returns (bitmap bytes, width, height, xoff, yoff) where the bitmap's
    top-left pixel sits at pen + (xoff, baseline - yoff).
    """
    if not segs:
        return b"", 0, 0, 0, 0
    xs = [p[0] for s in segs for p in s]
    ys = [p[1] for s in segs for p in s]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    # Pixel grid in font space: x in [floor(minx), ceil(maxx)),
    # y in [floor(miny), ceil(maxy)). Bitmap rows go top to bottom.
    gx0, gx1 = int(minx // 1), int(-(-maxx // 1))
    gy0, gy1 = int(miny // 1), int(-(-maxy // 1))
    w, h = gx1 - gx0, gy1 - gy0
    if w <= 0 or h <= 0:
        return b"", 0, 0, 0, 0
    # Supersampled coverage grid.
    sw, sh = w * SS, h * SS
    cov = bytearray(sw * sh)
    # Scale segments into supersampled grid space: origin at (gx0, gy1)
    # top-left, y down.
    ssegs = []
    for (x0, y0), (x1, y1) in segs:
        ax = (x0 - gx0) * SS
        ay = (gy1 - y0) * SS
        bx = (x1 - gx0) * SS
        by = (gy1 - y1) * SS
        ssegs.append(((ax, ay), (bx, by)))
    for row in range(sh):
        y = row + 0.5
        xs_at = []
        for (x0, y0), (x1, y1) in ssegs:
            if y0 == y1:
                continue
            lo, hi = (y0, y1) if y0 < y1 else (y1, y0)
            if lo <= y < hi:
                t = (y - y0) / (y1 - y0)
                xs_at.append(x0 + t * (x1 - x0))
        xs_at.sort()
        for k in range(0, len(xs_at) - 1, 2):
            a = max(0, int(xs_at[k] + 0.5))
            b = min(sw, int(xs_at[k + 1] + 0.5))
            for x in range(a, b):
                cov[row * sw + x] = 1
    # Box-average down to 1x.
    out = bytearray(w * h)
    for ry in range(h):
        for rx in range(w):
            s = 0
            for dy in range(SS):
                base = (ry * SS + dy) * sw + rx * SS
                s += sum(cov[base:base + SS])
            out[ry * w + rx] = round(255 * s / (SS * SS))
    return bytes(out), w, h, gx0, gy1


def build():
    fonts = {key: TTFont(path) for key, path in FONT_FILES.items()}
    out = bytearray()
    out += b"FNT1"
    out += struct.pack(">I", len(FACES))
    total_glyphs = 0
    for name, key, size in FACES:
        font = fonts[key]
        upm = font["head"].unitsPerEm
        cmap = font.getBestCmap()
        glyphs = []
        for ch in CHARSET:
            code = ord(ch)
            gname = cmap.get(code)
            if gname is None:
                print(f"MISSING {name} U+{code:04X} {ch!r}", file=sys.stderr)
                continue
            segs, adv = flatten_glyph(font, gname, upm, size)
            bitmap, w, h, xoff, yoff = rasterise(segs, size)
            glyphs.append((code, int(round(adv)), xoff, yoff, w, h, bitmap))
        total_glyphs += len(glyphs)
        nb = name.encode("ascii")
        out += struct.pack(">B", len(nb)) + nb
        out += struct.pack(">I", size)
        out += struct.pack(">I", len(glyphs))
        for code, adv, xoff, yoff, w, h, bitmap in glyphs:
            out += struct.pack(">IhhhHH", code, adv, xoff, yoff, w, h)
            out += bitmap
        print(f"face {name}: {len(glyphs)} glyphs, {size}px")
    with open("fonts.bin", "wb") as f:
        f.write(out)
    print(f"fonts.bin: {len(out)} bytes, {total_glyphs} glyphs total")


if __name__ == "__main__":
    build()
