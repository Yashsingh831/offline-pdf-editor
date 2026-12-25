# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""Opens a PDF and changes it. No window code here."""
import contextlib
import functools
import os
import re
import tempfile
import unicodedata
import winreg
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

import scan

pymupdf.TOOLS.mupdf_display_errors(False)

TEXT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP
AMOUNT = re.compile(r"^\(?[-+]?\s*(?:[^\W\d]{1,3}\.?)?\s*[^\w\s]?\s*[-+]?\d[\d.,' ]*\s*(?:%|[^\W\d]{3}|[^\w\s])?\)?$")
UNDO_LIMIT = 20  # shortcut: each step holds a whole copy of the PDF, store differences if memory matters
FONT_NOTE = "Used a similar font because the PDF's own could not be reused."
SIZE_NOTE = "Made the text smaller to fit."


class PdfError(Exception):
    """The message is shown to the user as is."""


class NeedsPassword(PdfError):
    """Opening again with the right password will work."""


@dataclass
class Unit:
    """One clickable piece of text."""
    rect: pymupdf.Rect
    text: str
    origin: pymupdf.Point
    size: float
    color: int = 0
    font: str = ""
    flags: int = 0
    block: int = -1
    centre: float = 0  # vertical middle of the letters, used to remove them
    widths: dict = field(default_factory=dict)
    scan: bool = False  # what the user sees is a picture
    ocr: bool = False  # there is no text in the file behind it
    drawn: bool = False  # what the user sees is a shape, with invisible text over it
    sign: object = None  # the currency sign before this number, when the file stores it apart


@dataclass
class Paragraph:
    rect: pymupdf.Rect
    text: str
    units: list
    lines: list  # units grouped by line


@dataclass
class Field:
    xref: int
    rect: pymupdf.Rect
    kind: str  # text, check or choice
    value: object
    choices: list


# ---------- fonts ----------

def _key(name):
    name = name.split("+")[-1].lower()
    name = re.sub(r"\(.*?\)", "", name)
    return re.sub(r"(psmt|mt|ps|regular)(?=$|[^a-z]|bold|italic)|[^a-z0-9]", "", name)


@functools.cache
def _windows_fonts():
    found = {}
    folder = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with contextlib.suppress(OSError), winreg.OpenKey(
            root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
        ) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, file, _ = winreg.EnumValue(key, i)
                if str(file).lower().endswith((".ttf", ".otf")):
                    found[_key(name)] = os.path.join(folder, file)
    return found


def _can_draw(font, text, widths):
    for ch in set(text) - {" "}:
        # Trimmed fonts can list a letter but hold no shape for it.
        if not font.has_glyph(ord(ch)) or font.glyph_bbox(ord(ch)).is_empty:
            return False
    return all(
        abs(font.glyph_advance(ord(ch)) - w) < 0.06 for ch, w in widths.items() if font.has_glyph(ord(ch))
    )


def _open_font(**source):
    with contextlib.suppress(Exception):
        return pymupdf.Font(**source)


def _pick_font(page, unit, text):
    """Return (font, note): the PDF's own font if it has every letter, else the closest."""
    for ch in text:
        if unicodedata.bidirectional(ch) in ("R", "AL") or 0x0900 <= ord(ch) <= 0x109F:
            raise PdfError("This app cannot write that script correctly yet, so nothing was changed.")
    key = _key(unit.font)
    if not unit.scan:
        for xref, ext, _, name, *_ in page.get_fonts(full=True):
            if _key(name) == key and ext not in ("n/a", ""):
                font = _open_font(fontbuffer=page.parent.extract_font(xref)[3])
                if font and _can_draw(font, text, unit.widths):
                    return font, ""
    bold = bool(unit.flags & pymupdf.TEXT_FONT_BOLD) or "bold" in key
    italic = bool(unit.flags & pymupdf.TEXT_FONT_ITALIC) or "italic" in key or "oblique" in key
    if unit.flags & pymupdf.TEXT_FONT_MONOSPACED or "courier" in key:
        family, short = "couriernew", "co"
    elif unit.flags & pymupdf.TEXT_FONT_SERIFED or "times" in key:
        family, short = "timesnewroman", "ti"
    else:
        family, short = "arial", "he"
    style = "bold" * bold + "italic" * italic
    builtin = {"he": ("helv", "hebo", "heit", "hebi"), "ti": ("tiro", "tibo", "tiit", "tibi"),
               "co": ("cour", "cobo", "coit", "cobi")}[short][bold + 2 * italic]
    note = "" if unit.scan else FONT_NOTE
    installed = _windows_fonts()
    standard = re.fullmatch(r"(helvetica|times|timesroman|courier)(bold)?(italic|oblique)?", key)
    options = [
        (dict(fontname=builtin) if standard else None, ""),
        (dict(fontfile=installed[key]) if key in installed else None, ""),
        (dict(fontfile=installed[family + style]) if family + style in installed else None, note),
        (dict(fontname=builtin), note),
        (dict(fontname="cjk"), note),
    ]
    for source, why in options:
        font = source and _open_font(**source)
        if font and _can_draw(font, text, {}):
            return font, why
    raise PdfError("No font on this PC has all of those characters, so nothing was changed.")


def _draw(page, origin, text, font, size, color):
    writer = pymupdf.TextWriter(page.rect)
    x = origin.x
    for word in text.split(" "):  # one word at a time, or spaces can be stored as non-breaking ones
        if word:
            writer.append((x, origin.y), word, font=font, fontsize=size)
        x += font.text_length(word + " ", size)
    writer.write_text(page, color=pymupdf.sRGB_to_pdf(color) if isinstance(color, int) else color)


# ---------- reading the page ----------

def _page_units(page):
    boxes = [w.rect for w in page.widgets()]
    pictures = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    units = []
    for number, block in enumerate(page.get_text("rawdict", flags=TEXT_FLAGS)["blocks"]):
        for line in block.get("lines", []):
            if line["dir"][0] < 0.999:
                continue  # sideways text is not editable
            run, last = [], None
            for span in line["spans"]:
                style = (span["font"], round(span["size"], 2), span["color"], span["alpha"])
                for ch in span["chars"]:
                    blank = ch["c"].isspace()
                    if last and (style != last[0] or (not blank and ch["bbox"][0] - last[1] > span["size"])):
                        units.append(_unit(run, number))
                        run = []
                    if not blank or run:
                        run.append((ch, span))
                    if not blank:
                        last = (style, ch["bbox"][2])
            units.append(_unit(run, number))
    units = [u for u in units if u]
    shapes = [d["rect"] for d in page.get_drawings()] if any(u.scan for u in units) else []
    kept = []
    for unit in units:
        middle = (unit.rect.tl + unit.rect.br) / 2
        if any(middle in box for box in boxes):
            continue
        if unit.scan and not any(middle in p for p in pictures):
            # Browsers draw letters as shapes when a font lacks them, with invisible text on top.
            if not any(shape in unit.rect + (-1, -1, 1, 1) for shape in shapes):
                continue  # invisible text with nothing to see
            unit.scan, unit.drawn = False, True
        kept.append(unit)
    return _join_signs(kept)


def _join_signs(units):
    """Attach a currency sign stored on its own to the number right after it."""
    for sign in [u for u in units if len(u.text) == 1 and unicodedata.category(u.text) == "Sc" and not u.scan]:
        for unit in units:
            if (unit is not sign and unit.text[0].isdigit() and abs(unit.origin.y - sign.origin.y) < 1
                    and -1 < unit.rect.x0 - sign.rect.x1 < 0.4 * unit.size):
                unit.sign = sign
                unit.rect = unit.rect | sign.rect
                unit.origin = pymupdf.Point(sign.origin.x, unit.origin.y)
                units = [u for u in units if u is not sign]
                break
    return units


def _unit(run, block):
    while run and run[-1][0]["c"].isspace():
        run.pop()
    if not run:
        return None
    first, span = run[0]
    rect = pymupdf.Rect(first["bbox"])
    for ch, _ in run:
        rect |= pymupdf.Rect(ch["bbox"])
    size = span["size"]
    return Unit(
        rect, "".join(ch["c"] for ch, _ in run), pymupdf.Point(first["origin"]), size, span["color"],
        span["font"], span["flags"], block, (first["bbox"][1] + first["bbox"][3]) / 2,
        {ch["c"]: (ch["bbox"][2] - ch["bbox"][0]) / size for ch, _ in run if not ch["c"].isspace()},
        scan=span["alpha"] == 0,
    )


def _around(units):
    rect = pymupdf.Rect(units[0].rect)
    for unit in units:
        rect |= unit.rect
    return rect


def _belongs(lower, upper):
    """Is lower part of the same paragraph as upper: overlapping it, or its very next line?"""
    a, b, size = _around(lower), _around(upper), lower[0].size
    if min(a.y1, b.y1) - max(a.y0, b.y0) > 0.5 * size:
        return a.x0 < b.x1 + size and b.x0 < a.x1 + size
    first, last = min(lower, key=lambda u: u.origin.y), max(upper, key=lambda u: u.origin.y)
    return (abs(a.x0 - b.x0) < 1 and abs(first.size - last.size) < 0.1 * size and first.color == last.color
            and first.origin.y - last.origin.y < 1.35 * size)


def _letters(page):
    return Counter(c for c in page.get_text("text", flags=TEXT_FLAGS) if not c.isspace())


def _edges(page):
    """Lines and box sides on the page: ([(x, y0, y1)], [(y, x0, x1)])."""
    upright, level = [], []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                r = pymupdf.Rect(item[1], item[2]).normalize()
            elif item[0] == "re":
                r = pymupdf.Rect(item[1]).normalize()
            else:
                continue
            if r.height > 2:
                upright += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
            if r.width > 2:
                level += [(r.y0, r.x0, r.x1), (r.y1, r.x0, r.x1)]
    return upright, level


def _keeps_right_edge(unit, units):
    if not AMOUNT.match(unit.text):
        return False
    others = [u for u in units if u is not unit and AMOUNT.match(u.text) and abs(u.origin.y - unit.origin.y) > 2]
    right = any(abs(u.rect.x1 - unit.rect.x1) < 1 for u in others)
    left = any(abs(u.rect.x0 - unit.rect.x0) < 1 for u in others)
    return right or not left


def _scan_colours(page, rect):
    """Return (paper, ink) as they appear around and inside rect."""
    pix = page.get_pixmap(matrix=pymupdf.Matrix(3, 3), clip=rect, alpha=False, colorspace=pymupdf.csRGB)
    w, h = pix.width, pix.height
    dots = [pix.pixel(x, y) for y in range(h) for x in range(w)]
    ring = [d for i, d in enumerate(dots) if i < w or i >= w * (h - 1) or i % w in (0, w - 1)]
    paper = tuple(sorted(d[c] for d in ring)[len(ring) // 2] for c in range(3))
    far = sorted(dots, key=lambda d: -sum(abs(a - b) for a, b in zip(d, paper)))[: max(1, len(dots) // 20)]
    ink = tuple(sum(d[c] for d in far) / len(far) for c in range(3))
    return tuple(c / 255 for c in paper), tuple(c / 255 for c in ink)


# ---------- the document ----------

class Editor:
    def __init__(self, path, password=""):
        self.path = os.fspath(path)
        self.sources = [self.path]  # files that must never be saved over
        self.password = password  # kept in memory only
        try:
            with open(path, "rb") as f:
                self.doc = pymupdf.open(stream=f.read(), filetype="pdf")
            self.protected = bool(self.doc.metadata and self.doc.metadata.get("encryption")) or bool(self.doc.needs_pass)
            opened = self.doc.authenticate(password) if password else not self.doc.needs_pass
            if opened and not self.doc.page_count:
                raise ValueError("no pages")
        except OSError as e:
            raise PdfError(f"Could not open the file: {e.strerror or e}") from e
        except Exception as e:
            raise PdfError("This file is damaged or is not a PDF.") from e
        if password and not opened:
            raise NeedsPassword("That password is not right.")
        if not opened:
            raise NeedsPassword("This PDF is protected with a password.")
        if not self.doc.permissions & pymupdf.PDF_PERM_MODIFY:
            raise NeedsPassword("The owner of this PDF has blocked editing. The owner password is needed to change it.")
        self.signed = self.doc.get_sigflags() > 0
        for page in self.doc:
            _straighten(page)
        self.ocr = {}
        self.history = []
        self.saved = 0  # history length at the last save
        self.steps = 0

    @property
    def dirty(self):
        return self.steps != self.saved

    @contextlib.contextmanager
    def _change(self, number=None):
        """One undoable step on a page, or on the whole document. Any failure puts everything back."""
        before = (self.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP), {k: list(v) for k, v in self.ocr.items()})
        try:
            yield self.doc if number is None else self.doc[number]
        except Exception as e:
            self._restore(before)
            if isinstance(e, PdfError):
                raise
            raise PdfError(f"That change did not work, so nothing was changed. ({e})") from e
        self.history = (self.history + [before])[-UNDO_LIMIT:]
        if self.steps < self.saved:
            self.saved = -1  # the saved state can no longer be reached by undoing
        self.steps += 1

    def _restore(self, state):
        self.doc = _load(state[0], self.password)
        self.ocr = state[1]

    def undo(self):
        if not self.history:
            return False
        self._restore(self.history.pop())
        self.steps -= 1
        return True

    def render(self, number, zoom):
        return self.doc[number].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("ppm")

    def units(self, number):
        return _page_units(self.doc[number]) + self.ocr.get(number, [])

    # ----- text -----

    def replace(self, number, changes):
        """Apply [(unit, new text)] as one step. Returns a note for the user, or ""."""
        notes = []
        with self._change(number) as page:
            units = self.units(number)
            jobs = []
            for unit, text in changes:
                text = " ".join(text.split())
                if unit.sign and AMOUNT.match(text) and not any(unicodedata.category(c) == "Sc" for c in text):
                    text = unit.sign.text + text
                if text:
                    font, note = _pick_font(page, unit, text)
                    origin, size = self._fit(page, unit, text, font, units)
                    notes += [note, SIZE_NOTE if size < unit.size * 0.99 else ""]
                    jobs.append((unit, text, font, origin, size))
            colours = {id(u): _scan_colours(page, u.rect) for u, _ in changes if u.scan}
            self._remove(number, page, [u for u, _ in changes], colours)
            for unit, text, font, origin, size in jobs:
                _draw(page, origin, text, font, size, colours[id(unit)][1] if unit.scan else unit.color)
        return " ".join(dict.fromkeys(filter(None, notes)))

    def _fit(self, page, unit, text, font, units):
        """Return (origin, size) that keeps clear of the neighbours."""
        width = font.text_length(text, unit.size)
        old = unit.rect
        keep_right = _keeps_right_edge(unit, units) and bool(AMOUNT.match(text))
        left, right = min(10, old.x0), max(page.rect.x1 - 10, old.x1)
        blocks = [(u.rect.x0, u.rect.x1) for u in units if u.rect != old and abs(u.origin.y - unit.origin.y) < unit.size / 2]
        blocks += [(x, x) for x, y0, y1 in _edges(page)[0] if y0 < unit.centre < y1]
        for x0, x1 in blocks:
            if x0 >= old.x1 - 1:
                right = min(right, max(x0 - 2, old.x1))
            elif x1 <= old.x0 + 1:
                left = max(left, min(x1 + 2, old.x0))
        room = old.x1 - left if keep_right else right - old.x0
        size = unit.size
        if width > max(room, old.width):
            size *= max(room, old.width) / width
            width = max(room, old.width)
            if size < unit.size * 0.6:
                raise PdfError("That text is too long for the space it has to fit in, so nothing was changed.")
        x = old.x1 - width if keep_right else unit.origin.x
        return pymupdf.Point(x, unit.origin.y), size

    @staticmethod
    def _strip(unit, units):
        """A thin strip across the letters. Removal takes every letter it touches, so it avoids other lines."""
        top, bottom = unit.rect.y0, unit.rect.y1
        for u in units:
            if u.rect.x0 < unit.rect.x1 and u.rect.x1 > unit.rect.x0:
                if u.origin.y < unit.origin.y - 1:
                    top = max(top, u.rect.y1)
                elif u.origin.y > unit.origin.y + 1:
                    bottom = min(bottom, u.rect.y0)
        middle, half = (top + bottom) / 2, max(0.1, min(unit.size * 0.12, (bottom - top) / 4))
        inset = min(unit.size * 0.05, unit.rect.width * 0.1)
        return pymupdf.Rect(unit.rect.x0 + inset, middle - half, unit.rect.x1 - inset, middle + half)

    def _remove(self, number, page, units, colours):
        in_file = [u for u in units if not u.ocr]
        in_file += [u.sign for u in in_file if u.sign]
        if in_file:
            everything = self.units(number)
            expected = _letters(page) - Counter(c for u in in_file for c in u.text if not c.isspace())
            for u in in_file:
                page.add_redact_annot(self._strip(u, everything), cross_out=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                  text=pymupdf.PDF_REDACT_TEXT_REMOVE)
            if _letters(page) != expected:
                raise PdfError("That text cannot be changed without damaging what is around it, so nothing was changed.")
        shapes = [u for u in in_file if u.drawn]
        if shapes:
            for u in shapes:
                page.add_redact_annot(u.rect + (-1, -1, 1, 1), cross_out=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, text=pymupdf.PDF_REDACT_TEXT_NONE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
        pictures = [u for u in units if u.scan]
        if pictures:
            for u in pictures:
                page.add_redact_annot(u.rect, cross_out=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                  text=pymupdf.PDF_REDACT_TEXT_NONE)
            for u in pictures:
                page.draw_rect(u.rect, color=None, fill=colours[id(u)][0])
            gone = [u.rect for u in pictures]
            self.ocr[number] = [u for u in self.ocr.get(number, []) if u.rect not in gone]

    def add_text(self, number, point, text):
        text = " ".join(text.split())
        if not text:
            return ""
        with self._change(number) as page:
            units = [u for u in self.units(number) if not u.scan]
            near = min(units, default=None, key=lambda u: max(u.rect.x0 - point.x, point.x - u.rect.x1, 0)
                       + 5 * max(u.rect.y0 - point.y, point.y - u.rect.y1, 0))  # same line beats closer heading
            style = near or Unit(pymupdf.Rect(), "", point, 11, font="Helvetica")
            font, note = _pick_font(page, style, text)
            width, room = font.text_length(text, style.size), page.rect.x1 - 5 - point.x
            size = style.size * min(1, room / width)
            if size < style.size * 0.6:
                raise PdfError("That text is too long to fit there. Click further to the left.")
            _draw(page, pymupdf.Point(point.x, point.y + size * 0.35), text, font, size, style.color)
        return " ".join(filter(None, [note, SIZE_NOTE if size < style.size * 0.99 else ""]))

    # ----- paragraphs -----

    def paragraphs(self, number):
        blocks = {}
        for unit in _page_units(self.doc[number]):
            if not unit.scan:
                blocks.setdefault(unit.block, []).append(unit)
        groups = []
        for units in sorted(blocks.values(), key=lambda b: min(u.origin.y for u in b)):
            # Text changed earlier is stored apart from its paragraph, so join the pieces again.
            for group in [g for g in groups if _belongs(units, g)]:
                groups.remove(group)
                units = group + units
            groups.append(units)
        found = []
        for units in groups:
            lines = []
            for unit in sorted(units, key=lambda u: (round(u.origin.y), u.rect.x0)):
                if lines and abs(lines[-1][-1].origin.y - unit.origin.y) < unit.size / 3:
                    lines[-1].append(unit)
                else:
                    lines.append([unit])
            if any(b.rect.x0 - a.rect.x1 > 1.5 * a.size for line in lines for a, b in zip(line, line[1:])):
                continue  # columns of a table, not a paragraph
            rect = _around(units)
            texts = []
            for line in lines:
                text = (line[0].sign.text if line[0].sign else "") + line[0].text
                for a, b in zip(line, line[1:]):
                    text += (" " if b.rect.x0 - a.rect.x1 > 0.1 * a.size else "")
                    text += (b.sign.text if b.sign else "") + b.text
                texts.append(text)
            ended = []  # was each line ended on purpose? None: it is the widest, so it cannot be told
            for i in range(1, len(lines)):
                end, start = lines[i - 1][-1], lines[i][0]
                word = len(start.text.split()[0]) / len(start.text) * start.rect.width
                used = end.rect.x1 - lines[i - 1][0].rect.x0
                ended.append(None if used > rect.width - 1 else used + word + 0.3 * end.size < rect.width)
            known = [e for e in ended if e is not None]
            text = texts[0]
            for on_purpose, line in zip(ended, texts[1:]):
                if on_purpose is None:
                    on_purpose = bool(known) and all(known)
                text += ("\n" if on_purpose else " ") + line
            found.append(Paragraph(rect, text, units, lines))
        return found

    def rewrite(self, number, para, text):
        """Replace a paragraph, re-wrapping to its old width. Returns a note, or ""."""
        with self._change(number) as page:
            main = max(para.units, key=lambda u: len(u.text))
            mixed = len({(u.font, round(u.size, 1), u.color) for u in para.units}) > 1
            rect, notes = para.rect, ["The paragraph now uses one style throughout." if mixed else ""]
            text = "\n".join(" ".join(line.split()) for line in text.strip().split("\n"))
            jobs = []
            if text:
                font, note = _pick_font(page, main, text.replace("\n", ""))
                notes.append(note)
                y = [line[0].origin.y for line in para.lines]
                lead = (y[-1] - y[0]) / (len(y) - 1) if len(y) > 1 else main.size * 1.2
                floor = self._space_below(number, page, para, y[-1])
                size = main.size
                while True:
                    scale = size / main.size
                    lines = _wrap(font, text, size, rect.width)
                    if y[0] + (len(lines) - 1) * lead * scale + size * 0.25 <= floor:
                        break
                    size *= 0.97
                    if size < max(main.size * 0.7, min(5, main.size)):
                        raise PdfError("There is not enough room for that much text, so nothing was changed.")
                notes.append(SIZE_NOTE if scale < 0.99 else "")
                shift = self._alignment(para)
                for i, line in enumerate(lines):
                    x = rect.x0 + shift * (rect.width - font.text_length(line, size))
                    jobs.append((pymupdf.Point(x, y[0] + i * lead * scale), line, font, size, main.color))
            self._remove(number, page, para.units, {})
            for job in jobs:
                if job[1]:
                    _draw(page, *job)
        return " ".join(filter(None, notes))

    @staticmethod
    def _alignment(para):
        """0 for left, 0.5 for centred, 1 for right."""
        def spread(values):
            return max(values) - min(values)
        left = [line[0].rect.x0 for line in para.lines]
        right = [line[-1].rect.x1 for line in para.lines]
        if spread(left) < 2 or len(left) < 2:
            return 0
        if spread(right) < 2:
            return 1
        return 0.5 if spread([a + b for a, b in zip(left, right)]) < 4 else 0

    def _space_below(self, number, page, para, last):
        rect, size = para.rect, para.units[-1].size
        tops = [page.rect.y1 - 20]
        tops += [u.origin.y - 0.8 * u.size for u in self.units(number)
                 if all(u.rect != p.rect for p in para.units) and u.rect.x0 < rect.x1 and u.rect.x1 > rect.x0]
        tops += [y for y, x0, x1 in _edges(page)[1] if x0 < rect.x1 and x1 > rect.x0]
        boxes = [w.rect for w in page.widgets()] + [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
        tops += [b.y0 for b in boxes if b.x0 < rect.x1 and b.x1 > rect.x0]
        return max(last + size * 0.25, min(y for y in tops + [page.rect.y1] if y > last))

    # ----- form fields -----

    def fields(self, number):
        kinds = {
            pymupdf.PDF_WIDGET_TYPE_TEXT: "text", pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "check",
            pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "choice", pymupdf.PDF_WIDGET_TYPE_LISTBOX: "choice",
        }
        found = []
        for w in self.doc[number].widgets():
            if w.field_type in kinds and not (w.field_flags or 0) & pymupdf.PDF_FIELD_IS_READ_ONLY:
                kind = kinds[w.field_type]
                value = w.field_value not in (False, None, "", "Off") if kind == "check" else w.field_value or ""
                choices = [c[1] if isinstance(c, (list, tuple)) else c for c in w.choice_values or []]
                found.append(Field(w.xref, w.rect, kind, value, choices))
        return found

    def set_field(self, number, xref, value):
        with self._change(number) as page:
            for w in page.widgets():
                if w.xref == xref:
                    w.field_value = value
                    w.update()
                    return
            raise PdfError("That form field is no longer there.")

    # ----- scans -----

    def read_scan(self, number):
        """Find words in the page's pictures. Returns how many phrases became clickable."""
        page = self.doc[number]
        pictures = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
        if not pictures:
            return 0
        zoom = min(200 / 72, 2500 / max(page.rect.width, page.rect.height))
        try:
            phrases = scan.read(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False), zoom)
        except scan.NoLanguage as e:
            raise PdfError("Windows has no text recognition language installed. Add one in Windows Settings, "
                           "under Time & language, Language & region.") from e
        except OSError as e:
            raise PdfError(f"Windows could not read this page. ({e})") from e
        known = [u.rect for u in _page_units(page)]
        shape = pymupdf.Font("helv")
        found = []
        for rect, text in phrases:
            middle = (rect.tl + rect.br) / 2
            if not any(middle in p for p in pictures) or any(middle in k for k in known):
                continue
            marks = [shape.glyph_bbox(ord(c)) for c in text if not c.isspace() and shape.has_glyph(ord(c))]
            low, high = min((m.y0 for m in marks), default=0), max((m.y1 for m in marks), default=0.72)
            size = rect.height / max(high - low, 0.3)
            found.append(Unit(rect + (-1.5, -1.5, 1.5, 1.5), text, pymupdf.Point(rect.x0, rect.y1 + low * size), size,
                              centre=middle.y, scan=True, ocr=True))
        self.ocr[number] = found
        return len(found)

    # ----- pages -----

    def arrange(self, order):
        """Put pages in this order; pages left out are deleted."""
        if not order:
            raise PdfError("A PDF needs at least one page, so nothing was deleted.")
        with self._change() as doc:
            _arrange(doc, order)
            self.ocr = {new: self.ocr[old] for new, old in enumerate(order) if old in self.ocr}

    def rotate(self, pages):
        """Turn pages a quarter to the right."""
        with self._change() as doc:
            for number in pages:
                doc[number].set_rotation(90)
                _straighten(doc[number])
                self.ocr.pop(number, None)

    def insert(self, path, at, password=""):
        """Put another PDF's pages before page number at. Returns (how many, note)."""
        other = Editor(path, password)
        count = other.doc.page_count
        with self._change() as doc:
            # Pages arrive already straightened, because Editor opened them.
            doc.insert_pdf(other.doc, start_at=at if at < doc.page_count else -1)
            self.ocr = {n + count if n >= at else n: units for n, units in self.ocr.items()}
        self.sources.append(other.path)
        if other.protected and not self.protected:
            return count, "The added file had a password, but the copy you save will not."
        return count, ""

    # ----- saving -----

    def save(self, path):
        self._write(path, self.doc)
        self.saved = self.steps

    def extract(self, pages, path):
        """Save only these pages as a new PDF, with the same protection."""
        part = _load(self.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP), self.password)
        try:
            _arrange(part, pages)
        except Exception as e:
            raise PdfError(f"Those pages could not be extracted. ({e})") from e
        self._write(path, part)

    def _write(self, path, doc):
        path = os.fspath(path)
        temp = None
        try:
            for source in self.sources:
                if os.path.exists(path) and os.path.exists(source) and os.path.samefile(path, source):
                    raise PdfError("That is the original file. Choose another name so the original is kept.")
            handle, temp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
            with os.fdopen(handle, "wb") as f:
                f.write(_compact(doc, self.password))
            os.replace(temp, path)
        except OSError as e:
            if temp:
                with contextlib.suppress(OSError):
                    os.remove(temp)
            raise PdfError(f"Could not save there: {e.strerror or e}. Is the file open in another program?") from e


def _straighten(page):
    """Store a turned page upright, looking the same, so positions match what the user sees."""
    if not page.rotation:
        return
    full, seen = page.mediabox, page.cropbox
    if seen != full:
        # remove_rotation() ignores cropping, so make the visible part the whole page first.
        page.set_mediabox(pymupdf.Rect(seen.x0, full.y1 - seen.y1, seen.x1, full.y1 - seen.y0))
    doc, turn = page.parent, page.rotation
    for xref in [w.xref for w in page.widgets()]:
        kind, angle = doc.xref_get_key(xref, "MK/R")  # a field's own direction, counted the other way round
        doc.xref_set_key(xref, "MK/R", str(((int(angle) if kind == "int" else 0) - turn) % 360))
    page.remove_rotation()
    box = " ".join(f"{v:g}" for v in page.mediabox)
    doc.xref_set_key(page.xref, "CropBox", f"[{box}]")  # or one inherited from the document applies


def _load(data, password):
    doc = pymupdf.open(stream=data, filetype="pdf")
    if password:
        doc.authenticate(password)
    return doc


def _own_settings(doc, xref):
    """Copy onto a page what it takes from its group, as moving it can change its group. Returns its groups."""
    groups = set()
    for key in ("Resources", "MediaBox", "CropBox", "Rotate"):
        at = xref
        for _ in range(50):  # a damaged file could loop
            kind, value = doc.xref_get_key(at, key)
            if kind != "null":
                if at != xref:
                    doc.xref_set_key(xref, key, value)
                break
            kind, parent = doc.xref_get_key(at, "Parent")
            if kind != "xref":
                break
            at = int(parent.split()[0])
            groups.add(at)
    return groups


def _listed(doc, number):
    """The pictures and drawings a page may use, whether or not it does."""
    return {item[0] for item in doc.get_page_images(number) + doc.get_page_xobjects(number)}


def _arrange(doc, order):
    """Keep only the pages in order, in that order.

    Not doc.select(), which breaks fillable forms.
    """
    groups = set().union(*(_own_settings(doc, page.xref) for page in doc))
    for group in groups:
        doc.xref_set_key(group, "Resources", "null")  # every page has its own now
    gone = [i for i in range(doc.page_count) if i not in set(order)]
    if gone:
        lost = set().union(*(_listed(doc, i) for i in gone))
        for i in set(order):
            # Some files list every picture for every page, which would keep deleted ones in the file.
            if _listed(doc, i) & lost - {im["xref"] for im in doc[i].get_image_info(xrefs=True)}:
                doc[i].clean_contents()
        marks = doc.get_toc(simple=False)
        kept, level = [], 0
        for mark in marks:
            if mark[2] - 1 not in gone:
                level = mark[0] = min(mark[0], level + 1)
                kept.append(mark)
        if len(kept) < len(marks):
            doc.set_toc(kept)
        refs = {}
        for i in reversed(gone):
            page = doc[i]
            widget = page.first_widget
            while widget:
                widget = page.delete_widget(widget)
            refs[f"{page.xref} 0 R"] = page.xref
            page = None
            doc.delete_page(i)
        # Bookmarks, links and reading aids can still point at a deleted page and keep it in the file.
        for xref in range(1, doc.xref_length()):
            with contextlib.suppress(Exception):
                if doc.xref_get_key(xref, "Pg")[1] in refs:
                    doc.update_object(xref, f"<</Type/StructElem/S/NonStruct/P {doc.xref_get_key(xref, 'P')[1]}>>")
        for xref in refs.values():
            doc.update_object(xref, "<<>>")
    now = [i for i in range(doc.page_count + len(gone)) if i not in set(gone)]
    for place, wanted in enumerate(order):
        at = now.index(wanted)
        if at != place:
            doc.move_page(at, place)
            now.insert(place, now.pop(at))


def _compact(doc, password):
    """The finished file, with unused letters cut from fonts if that changes nothing visible."""
    whole = doc.tobytes(garbage=4, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    if doc.page_count > 30:  # shortcut: comparing every page is slow, compare only pages using changed fonts if size matters
        return whole
    with contextlib.suppress(Exception):
        trimmed = _load(whole, password)
        trimmed.subset_fonts()
        small = trimmed.tobytes(garbage=4, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        after = _load(small, password)
        if len(small) < len(whole) and all(
            a.get_text() == b.get_text() and a.get_pixmap(dpi=100).samples == b.get_pixmap(dpi=100).samples
            for a, b in zip(doc, after)
        ):
            return small
    return whole


def _wrap(font, text, size, width):
    lines = []
    for part in text.split("\n"):
        line = ""
        for word in part.split(" "):
            longer = f"{line} {word}" if line else word
            if font.text_length(longer, size) <= width + 0.5:
                line = longer
                continue
            if line:
                lines.append(line)
            while font.text_length(word, size) > width + 0.5 and len(word) > 1:
                cut = next(n for n in range(len(word) - 1, 0, -1) if n == 1 or font.text_length(word[:n], size) <= width)
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines
