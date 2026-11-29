#!/usr/bin/env python3
"""Draw one 1024x1024 news image for Saturday 28 November 2026.

Pure Python standard library: no third-party packages, no network.
Reads fonts.bin (bitmap glyphs extracted from local DejaVu fonts by
extract_fonts.py) and writes entry.png to $MAKEFUN_OUTPUT_DIR
(default: the current directory).

Layout: a masthead with the date, then six story cards in a 2x3 grid,
each with a region kicker, a headline, a short deck and a number badge.
All text is plain ASCII so every glyph is covered by fonts.bin.
"""
import hashlib
import os
import struct
import sys
import zlib

W = 1024
H = 1024

# Palette.
BG = (15, 29, 51)        # deep navy page background
GOLD = (201, 162, 39)    # masthead accents
PAPER = (251, 248, 241)  # card background
NAVY = (18, 35, 61)      # headline ink
DECK = (58, 71, 87)      # deck ink
WHITE = (255, 255, 255)
FOOT = (143, 163, 188)   # footer ink on navy


# ---------------------------------------------------------------- fonts
class Face:
    """One bitmap face from fonts.bin: codepoint -> glyph record."""

    def __init__(self, name, size, glyphs):
        self.name = name
        self.size = size
        self.glyphs = glyphs  # code -> (advance, xoff, yoff, w, h, bytes)

    def width(self, text):
        total = 0
        for ch in text:
            g = self.glyphs.get(ord(ch))
            if g is None:
                raise KeyError(f"missing glyph {ch!r} in face {self.name}")
            total += g[0]
        return total

    def has(self, text):
        return all(ord(ch) in self.glyphs for ch in text)


def load_fonts(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"FNT1":
        raise ValueError("bad fonts.bin magic")
    pos = 4
    (nfaces,) = struct.unpack_from(">I", data, pos)
    pos += 4
    faces = {}
    for _ in range(nfaces):
        (nlen,) = struct.unpack_from(">B", data, pos)
        pos += 1
        name = data[pos:pos + nlen].decode("ascii")
        pos += nlen
        (size, nglyphs) = struct.unpack_from(">II", data, pos)
        pos += 8
        glyphs = {}
        for _ in range(nglyphs):
            code, adv, xoff, yoff, w, h = struct.unpack_from(">IhhhHH", data, pos)
            pos += 14
            bitmap = data[pos:pos + w * h]
            pos += w * h
            glyphs[code] = (adv, xoff, yoff, w, h, bitmap)
        faces[name] = Face(name, size, glyphs)
    return faces


# ---------------------------------------------------------------- canvas
class Canvas:
    def __init__(self, w, h, bg):
        self.w = w
        self.h = h
        self.px = bytearray(bg) * (w * h)

    def _idx(self, x, y):
        return (y * self.w + x) * 3

    def rect(self, x, y, w, h, color):
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.w, x + w), min(self.h, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        row = bytes(color) * (x1 - x0)
        for yy in range(y0, y1):
            i = self._idx(x0, yy)
            self.px[i:i + len(row)] = row

    def circle(self, cx, cy, r, color):
        for dy in range(-r, r + 1):
            dx = int((r * r - dy * dy) ** 0.5)
            self.rect(cx - dx, cy + dy, 2 * dx + 1, 1, color)

    def blit(self, bitmap, bw, bh, dx, dy, color):
        """Paste a grayscale coverage bitmap; color is the ink."""
        for row in range(bh):
            yy = dy + row
            if yy < 0 or yy >= self.h:
                continue
            base = row * bw
            for col in range(bw):
                a = bitmap[base + col]
                if a == 0:
                    continue
                xx = dx + col
                if xx < 0 or xx >= self.w:
                    continue
                i = self._idx(xx, yy)
                if a == 255:
                    self.px[i] = color[0]
                    self.px[i + 1] = color[1]
                    self.px[i + 2] = color[2]
                else:
                    inv = 255 - a
                    self.px[i] = (color[0] * a + self.px[i] * inv) // 255
                    self.px[i + 1] = (color[1] * a + self.px[i + 1] * inv) // 255
                    self.px[i + 2] = (color[2] * a + self.px[i + 2] * inv) // 255

    def text(self, face, x, baseline, s, color):
        pen = x
        for ch in s:
            adv, xoff, yoff, w, h, bitmap = face.glyphs[ord(ch)]
            if w and h:
                self.blit(bitmap, w, h, pen + xoff, baseline - yoff, color)
            pen += adv
        return pen

    def text_right(self, face, x_right, baseline, s, color):
        return self.text(face, x_right - face.width(s), baseline, s, color)

    def text_centre(self, face, cx, baseline, s, color):
        return self.text(face, cx - face.width(s) // 2, baseline, s, color)


# ---------------------------------------------------------------- text wrap
def wrap(face, text, max_w):
    """Greedy word wrap; returns a list of lines, each <= max_w pixels."""
    space_w = face.width(" ")
    lines = []
    for para in text.split("\n"):
        words = para.split(" ")
        cur = ""
        cur_w = 0
        for word in words:
            ww = face.width(word)
            add = ww if not cur else space_w + ww
            if cur and cur_w + add > max_w:
                lines.append(cur)
                cur, cur_w = word, ww
            else:
                cur = (cur + " " + word) if cur else word
                cur_w += add
        if cur:
            lines.append(cur)
    return lines


def paragraph(canvas, face, x, first_baseline, text, max_w, leading,
              color, max_lines):
    """Draw a wrapped paragraph; returns the lines drawn.

    Raises if the text needs more lines than max_lines, so an overlong
    story fails loudly instead of overflowing its card.
    """
    lines = wrap(face, text, max_w)
    if len(lines) > max_lines:
        raise ValueError(f"text overflows: {len(lines)} > {max_lines} "
                         f"lines for {text[:40]!r}")
    y = first_baseline
    for line in lines:
        canvas.text(face, x, y, line, color)
        y += leading
    return lines


# ---------------------------------------------------------------- PNG out
def write_png(canvas, path):
    raw = bytearray()
    stride = canvas.w * 3
    for y in range(canvas.h):
        raw.append(0)  # filter: none
        start = y * stride
        raw += canvas.px[start:start + stride]
    comp = zlib.compress(bytes(raw), 9)

    def chunk(kind, payload):
        out = struct.pack(">I", len(payload)) + kind + payload
        out += struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        return out

    ihdr = struct.pack(">IIBBBBB", canvas.w, canvas.h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", ihdr)
    png += chunk(b"IDAT", comp)
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ---------------------------------------------------------------- content
# Six stories from Saturday 28 November 2026, each verified against a
# wire-service report that day. Sources: AP, Reuters, CNA (Focus Taiwan).
# 1. Kunar, Afghanistan: AP - blast at a school, 10 killed, 110 hurt.
# 2. Ukraine war: Reuters - Russia says 1,246 drones downed overnight.
# 3. Riyadh: Reuters - Saudi defences down a Houthi cruise missile.
# 4. Taiwan: AP / CNA - local elections; nuclear referendum passes.
# 5. Victoria: AP - conservatives end 12 years of Labor rule.
# 6. France: Reuters - 44,500 march; turnout sharply down.
STORIES = [
    ("AFGHANISTAN", "School blast kills 10, wounds 110",
     "Most of the hurt are children. A depot of mining explosives beside "
     "the school blew up; officials blame negligence.",
     (179, 64, 46), "AP"),
    ("UKRAINE WAR", "Russia claims 1,246 drones downed",
     "Moscow calls it a record overnight wave; Kyiv says Russia sent 162 "
     "drones and offers a Black Sea truce.",
     (46, 111, 179), "REUTERS"),
    ("SAUDI ARABIA", "Houthi missile aimed at Riyadh downed",
     "Saudi defences shoot down a cruise missile overnight; the Houthis "
     "claim strikes on the airport and energy sites.",
     (23, 126, 107), "REUTERS"),
    ("TAIWAN", "Taiwan votes; nuclear vote passes",
     "Local polls across 22 cities and counties; a referendum to end the "
     "nuclear-free policy wins in the early count.",
     (122, 79, 163), "AP / CNA"),
    ("AUSTRALIA", "Landslide ends 12 years of Labor",
     "Conservatives sweep Victoria; Jess Wilson is set to be premier as "
     "the Labor premier loses his own seat.",
     (185, 122, 18), "AP"),
    ("FRANCE", "44,500 march; turnout falls sharply",
     "Largely peaceful protests over violence against women, living costs "
     "and student rights draw far fewer than last week.",
     (74, 107, 138), "REUTERS"),
]

MASTHEAD_TITLE = "WORLD NEWS"
MASTHEAD_DATE = "SATURDAY 28 NOVEMBER 2026"
MASTHEAD_TAG = "SIX STORIES"
FOOTER = "Sources: AP, Reuters, CNA  |  All events of 28 November 2026"

# Card grid geometry.
MARGIN = 28
GAP_X = 20
GAP_Y = 16
CARD_W = 474
CARD_H = 258
GRID_TOP = 172
CARD_X = (MARGIN, MARGIN + CARD_W + GAP_X)
CARD_Y = (GRID_TOP, GRID_TOP + CARD_H + GAP_Y,
          GRID_TOP + 2 * (CARD_H + GAP_Y))
TEXT_X = 22          # card text inset
TEXT_W = CARD_W - 2 * TEXT_X
KICKER_Y = 40        # baseline offset inside a card
HEAD_Y = 82
DECK_Y = 152
BADGE_R = 23


def draw_card(canvas, faces, x, y, number, kicker, headline, deck,
              accent, source):
    canvas.rect(x, y, CARD_W, CARD_H, PAPER)
    canvas.rect(x, y, CARD_W, 6, accent)
    # Number badge, top right.
    cx = x + CARD_W - TEXT_X - BADGE_R
    cy = y + KICKER_Y
    canvas.circle(cx, cy, BADGE_R, accent)
    num = str(number)
    face_num = faces["bold40"]
    canvas.text_centre(face_num, cx, cy + 14, num, WHITE)
    # Kicker, headline, deck.
    face_kick = faces["bold19"]
    canvas.text(face_kick, x + TEXT_X, y + KICKER_Y, kicker, accent)
    paragraph(canvas, faces["bold25"], x + TEXT_X, y + HEAD_Y,
              headline, TEXT_W, 32, NAVY, 2)
    paragraph(canvas, faces["regular18"], x + TEXT_X, y + DECK_Y,
              deck, TEXT_W, 24, DECK, 3)
    # Source credit, bottom left, in the card accent colour.
    canvas.text(faces["regular16"], x + TEXT_X, y + CARD_H - 18,
                "Source: " + source, accent)


def draw(faces):
    canvas = Canvas(W, H, BG)
    # Masthead.
    canvas.text(faces["bold64"], MARGIN, 82, MASTHEAD_TITLE, WHITE)
    canvas.text_right(faces["bold18"], W - MARGIN, 48, MASTHEAD_TAG, GOLD)
    canvas.text(faces["bold30"], MARGIN, 130, MASTHEAD_DATE, GOLD)
    canvas.rect(0, 150, W, 3, GOLD)
    # Story cards, 2 columns x 3 rows.
    for i, (kicker, headline, deck, accent, source) in enumerate(STORIES):
        x = CARD_X[i % 2]
        y = CARD_Y[i // 2]
        draw_card(canvas, faces, x, y, i + 1, kicker, headline, deck,
                  accent, source)
    # Footer.
    canvas.text_centre(faces["regular16"], W // 2, 1008, FOOTER, FOOT)
    return canvas


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    faces = load_fonts(os.path.join(here, "fonts.bin"))
    # Every drawn string must be covered by its face, or fail loudly.
    for face_name, s in (("bold64", MASTHEAD_TITLE),
                         ("bold30", MASTHEAD_DATE),
                         ("bold18", MASTHEAD_TAG),
                         ("regular16", FOOTER)):
        if not faces[face_name].has(s):
            raise ValueError(f"uncovered text in {face_name}: {s!r}")
    for kicker, headline, deck, _, source in STORIES:
        for face_name, s in (("bold19", kicker), ("bold25", headline),
                             ("regular18", deck),
                             ("regular16", "Source: " + source)):
            if not faces[face_name].has(s):
                raise ValueError(f"uncovered text in {face_name}: {s!r}")
    canvas = draw(faces)
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", ".")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "entry.png")
    size = write_png(canvas, path)
    with open(path, "rb") as f:
        digest = hashlib.md5(f.read()).hexdigest()
    print(f"wrote {path}: {size} bytes, md5 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
