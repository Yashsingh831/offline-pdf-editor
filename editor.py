# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""Opens a PDF and changes it. No window code here."""
import contextlib
import functools
import itertools
import math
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


@dataclass
class Mark:
    """A comment, a highlight or a drawing."""
    xref: int
    rect: pymupdf.Rect
    text: str


@dataclass
class Picture:
    rect: pymupdf.Rect
    name: str  # what the page calls it
    place: int  # which use of that name on the page
    shape: pymupdf.Matrix  # how it is stretched and turned


DRAWINGS = (pymupdf.PDF_ANNOT_INK, pymupdf.PDF_ANNOT_LINE, pymupdf.PDF_ANNOT_SQUARE, pymupdf.PDF_ANNOT_CIRCLE)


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


def _font_for(text):
    """A font that has every letter of text, or None."""
    for name in ("helv", "segoeui.ttf", "arial.ttf", "seguisym.ttf", "Nirmala.ttc", "msyh.ttc", "msgothic.ttc", "malgun.ttf"):
        path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name)
        with contextlib.suppress(Exception):
            font = _shared_font(name if name == "helv" else path)
            if all(c.isspace() or font.has_glyph(ord(c)) for c in text):
                return font


@functools.lru_cache(maxsize=None)
def _shared_font(name):
    return pymupdf.Font(name) if name == "helv" else pymupdf.Font(fontfile=name)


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
    page.wrap_contents()  # write_text, unlike insert_text, keeps any scaling the page's own code leaves behind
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


def _letter_boxes(page):
    """For each line of text: [(letter, the box its ink fills, a thin strip through its middle)]."""
    for block in page.get_text("rawdict", flags=TEXT_FLAGS)["blocks"]:
        for line in block.get("lines", []):
            if _slanted(line):
                continue  # its letters' boxes cover far more than the letters
            letters = []
            for span in line["spans"]:
                size = span["size"]
                for ch in span["chars"]:
                    box, y = pymupdf.Rect(ch["bbox"]), ch["origin"][1]
                    if line["dir"][0] > 0.999:
                        box.y0, box.y1 = y - 0.75 * size, y + 0.22 * size
                    # Removal takes every letter it touches, so the strips keep clear of the neighbours.
                    dx, dy = box.width * 0.4, box.height * 0.46
                    if not box.is_empty:
                        letters.append((ch["c"], box, box + (dx, dy, -dx, -dy)))
            yield letters


def _slanted(line):
    return max(map(abs, line["dir"])) < 0.999


def _slanted_letters(page):
    """[(letter, its middle)] of text such as a watermark across the page."""
    found = []
    for block in page.get_text("rawdict", flags=TEXT_FLAGS)["blocks"]:
        for line in block.get("lines", []):
            if _slanted(line):
                found += [(ch["c"], (pymupdf.Rect(ch["bbox"]).tl + pymupdf.Rect(ch["bbox"]).br) / 2)
                          for span in line["spans"] for ch in span["chars"]]
    return found


def _straight_words(page):
    """The page's words, leaving out slanted ones."""
    blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_WORDS)["blocks"]
    slanted = {(b["number"], i) for b in blocks for i, line in enumerate(b.get("lines", [])) if _slanted(line)}
    return [w for w in page.get_text("words") if (w[5], w[6]) not in slanted]


WATERMARK = re.compile(rb"/OpeMark\d+\s+Do\b")


@contextlib.contextmanager
def _watermark_aside(page, box=None):
    """Take this app's own watermark off while text is removed, or letters crossing that text would go too.

    It stays off if all of it lies in box.
    """
    doc, code = page.parent, page.read_contents()
    names = [m.group().split()[0][1:].decode() for m in WATERMARK.finditer(code)]
    if names:
        forms = {n: doc.xref_get_key(page.xref, f"Resources/XObject/{n}")[1] for n in names}
        everything = Counter(_slanted_letters(page))
        _set_code(page, WATERMARK.sub(b"", code))
        mine = everything - Counter(_slanted_letters(page))
        if box is not None and all(middle in box for _, middle in mine):
            forms = {}
    yield
    if names:
        page.wrap_contents()
        for name, form in forms.items():
            _set(doc, page.xref, f"Resources/XObject/{name}", form)
            pymupdf.TOOLS._insert_contents(page, f"\nq /{name} Do Q\n".encode(), True)


def _around_boxes(boxes):
    whole = pymupdf.Rect(boxes[0])
    for box in boxes:
        whole |= box
    return whole


def _drawings_outside(page, box):
    return Counter(tuple(round(v) for v in d["rect"]) for d in page.get_drawings()
                   if not (d["rect"] + (-0.1, -0.1, 0.1, 0.1)).intersects(box))


def _inside(rect, box):
    """Also right for lines, whose box has no height or no width."""
    return box.x0 <= rect.x0 and box.y0 <= rect.y0 and rect.x1 <= box.x1 and rect.y1 <= box.y1


def _shows_under(drawing, box):
    """Does a drawing still say something under box? Table lines and backgrounds that run past it do not."""
    for item in drawing["items"]:
        if item[0] == "re" and _inside(item[1], box):
            return True  # such as one square of a QR code
        if item[0] == "l":
            level = abs(item[1].x - item[2].x) < 0.1 or abs(item[1].y - item[2].y) < 0.1
            around = pymupdf.Rect(item[1], item[2]).normalize()
            if _inside(around, box) or (not level and around.intersects(box)):
                return True
        if item[0] == "c" and _around_boxes([pymupdf.Rect(p, p) + (-0.1, -0.1, 0.1, 0.1) for p in item[1:]]).intersects(box):
            return True
        if item[0] == "qu" and item[1].rect.intersects(box):
            return True
    return False


def _words(text):
    """The words worth looking for elsewhere."""
    return {w for w in (part.strip(".,:;!?()[]{}'\"").casefold() for part in re.split(r"[\s<>]+", text)) if len(w) >= 4}


STRING = rb"(?:\((?:\\.|[^\\()]|\((?:\\.|[^\\()])*\))*\)|<(?!<)[0-9A-Fa-f\s]*>)"
SPOKEN = re.compile(rb"/(?:ActualText|Alt|E)\s*" + STRING, re.S)
SPOKEN_TAG = re.compile(rb"/(?:ActualText|Alt|E|T)\s*" + STRING, re.S)


def _drop_spoken_text(doc, page):
    """Remove the page's hidden copies of its words, kept for screen readers and copying."""
    for xref in page.get_contents() + [x[0] for x in page.get_xobjects()]:
        data = doc.xref_stream(xref) or b""
        if SPOKEN.search(data):
            doc.update_stream(xref, SPOKEN.sub(b"", data))
    for xref in range(1, doc.xref_length()):
        if doc.xref_is_stream(xref):
            continue
        text = doc.xref_object(xref, compressed=True).encode("utf-8", "surrogateescape")
        tag = doc.xref_get_key(xref, "S")[0] == "name" and doc.xref_get_key(xref, "P")[0] == "xref"
        if tag and doc.xref_get_key(xref, "Pg")[1] not in ("null", f"{page.xref} 0 R"):
            continue  # belongs to another page
        if tag or b"/ActualText" in text:
            shorter = (SPOKEN_TAG if tag else SPOKEN).sub(b"", text)
            if shorter != text:
                doc.update_object(xref, shorter.decode("utf-8", "surrogateescape"))


def _read_picture(path):
    """Returns (data, how far to turn it, width, height)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
        pix = pymupdf.Pixmap(data)
        image = pymupdf.mupdf.fz_new_image_from_buffer(pymupdf.mupdf.fz_new_buffer_from_copied_data(data))
        turned = {2: 90, 3: 180, 4: 270}.get(pymupdf.mupdf.fz_image_orientation(image), 0)  # how the camera was held
    except OSError as e:
        raise PdfError(f"Could not open the picture: {e.strerror or e}") from e
    except Exception as e:
        raise PdfError("That file is not a picture this app can read.") from e
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    # Encoded again, because photos can carry the place where they were taken.
    data = pix.tobytes("png") if pix.alpha or not data.startswith(b"\xff\xd8") else pix.tobytes("jpeg", jpg_quality=92)
    return data, turned, *((pix.height, pix.width) if turned in (90, 270) else (pix.width, pix.height))


def _shown(name):
    """Finds where a page draws the picture it calls name."""
    return re.compile(rb"/" + re.escape(name.encode()) + rb"\s+Do\b")


def _look(page, rect):
    return page.get_pixmap(clip=rect, dpi=50, colorspace=pymupdf.csRGB, alpha=False, annots=False).samples


def _take_out(page, picture, instead=b""):
    code = page.read_contents()
    use = list(_shown(picture.name).finditer(code))[picture.place]
    _set_code(page, code[:use.start()] + instead + code[use.end():])


def _set_code(page, code):
    xref = page.parent.get_new_xref()  # a new stream, as pages can share one
    page.parent.update_object(xref, "<<>>")
    page.parent.update_stream(xref, code)
    page.set_contents(xref)


def _in_file(page, shape):
    """The matrix a page needs to draw a picture with this shape on screen."""
    return pymupdf.Matrix(1, 0, 0, -1, 0, 1) * shape * ~page.transformation_matrix


def _put_back(page, picture, box):
    """Draw a picture that was taken out, on top of the page and fitted to box."""
    page.wrap_contents()
    numbers = " ".join(f"{v:.4f}" for v in _in_file(page, picture.shape * picture.rect.torect(box)))
    pymupdf.TOOLS._insert_contents(page, f"\nq {numbers} cm /{picture.name} Do Q\n".encode(), True)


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
                data = f.read()
            self.size = len(data)
            self.doc = pymupdf.open(stream=data, filetype="pdf")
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
        self.owner = not self.protected or bool(self.doc.authenticate(password) & 4)
        self.lock = None  # for saved copies: None keeps the protection, "" removes it, else the new password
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
        before = (self.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP), {k: list(v) for k, v in self.ocr.items()},
                  self.lock)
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
        self.ocr, self.lock = state[1:]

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
            with _watermark_aside(page):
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
        self.ocr[number] = self._read(self.doc[number])
        return len(self.ocr[number])

    def make_searchable(self, progress=lambda number: None):
        """Put invisible words over every picture of text. Returns (pages changed, words that could not be written)."""
        pages = missed = 0
        with self._change() as doc:
            for page in doc:
                progress(page.number)
                found = self._read(page)
                writer = pymupdf.TextWriter(page.rect)
                for unit in found:
                    font = _font_for(unit.text)
                    if not font:
                        missed += 1
                        continue
                    seen = unit.rect + (1.5, 1.5, -1.5, -1.5)
                    # As wide as in the picture, so that a search marks the right place.
                    size = seen.width / font.text_length(unit.text, 1) if len(unit.text) > 2 else unit.size
                    writer.append(unit.origin, unit.text, font=font, fontsize=size)
                self.ocr.pop(page.number, None)
                if writer.text_rect:
                    page.wrap_contents()
                    writer.write_text(page, render_mode=3)
                    pages += 1
            if not pages:
                raise PdfError("No pictures with readable text were found that are not searchable already.")
        return pages, missed

    @staticmethod
    def _read(page):
        """Units for the words in the page's pictures that are not in the file as text."""
        pictures = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
        if not pictures:
            return []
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
        return found

    # ----- comments and highlights -----

    def marks(self, number, *kinds):
        """kinds: pymupdf.PDF_ANNOT_TEXT for comments, PDF_ANNOT_HIGHLIGHT, or DRAWINGS."""
        return [Mark(a.xref, pymupdf.Rect(a.rect), a.info["content"]) for a in self.doc[number].annots(types=kinds)]

    def add_comment(self, number, point, text):
        if text.strip():
            with self._change(number) as page:
                page.add_text_annot(point, text.strip())

    def set_comment(self, number, xref, text):
        """Change a comment; no text deletes it."""
        with self._change(number) as page:
            note = page.load_annot(xref)
            if text.strip():
                note.set_info(content=text.strip())
                note.update()
            else:
                page.delete_annot(note)

    def selection(self, number, start, stop):
        """The boxes of the words between two points, one for each line, whichever way it was dragged."""
        words = _straight_words(self.doc[number])
        area = pymupdf.Rect(start, stop).normalize() + (-0.5, -0.5, 0.5, 0.5)
        if not any(area.intersects(w[:4]) for w in words):
            return []

        def nearest(p):
            return min(range(len(words)), key=lambda i: (
                max(words[i][1] - p.y, p.y - words[i][3], 0), max(words[i][0] - p.x, p.x - words[i][2], 0)))
        first, last = sorted((nearest(start), nearest(stop)))
        a, b = words[first], words[last]
        if min(a[3], b[3]) - max(a[1], b[1]) > 0.5 * min(a[3] - a[1], b[3] - b[1]):  # along one row, also of a table
            middle = pymupdf.Rect(area.x0, (a[1] + a[3]) / 2 - 1, area.x1, (a[1] + a[3]) / 2 + 1)
            chosen = [w for w in words if middle.intersects(w[:4])]
        else:
            chosen = words[first:last + 1]
        lines = {}
        for w in chosen:
            lines.setdefault(w[5:7], []).append(pymupdf.Rect(w[:4]))
        return [_around_boxes(boxes) for boxes in lines.values()]

    def highlight(self, number, start, stop):
        boxes = self.selection(number, start, stop)
        if not boxes:
            box = pymupdf.Rect(start, stop).normalize()
            pictures = [pymupdf.Rect(i["bbox"]) for i in self.doc[number].get_image_info()]
            if box.is_empty or not any(box.intersects(p) for p in pictures):
                raise PdfError("There is no text there to highlight.")
            boxes = [box]  # on a scan, colour the area itself
        with self._change(number) as page:
            page.add_highlight_annot(boxes)

    def remove_mark(self, number, xref):
        with self._change(number) as page:
            page.delete_annot(page.load_annot(xref))

    def add_drawing(self, number, shape, points, color):
        """shape is pen, line, arrow, box or circle. All but pen use the first and last point."""
        first, last = pymupdf.Point(points[0]), pymupdf.Point(points[-1])
        with self._change(number) as page:
            if shape == "pen":
                note = page.add_ink_annot([[tuple(p) for p in points]])
            elif shape in ("line", "arrow"):
                note = page.add_line_annot(first, last)
                if shape == "arrow":
                    note.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_CLOSED_ARROW)
            else:
                box = pymupdf.Rect(first, last).normalize()
                if box.width < 3 or box.height < 3:
                    raise PdfError("Drag a larger box to draw that shape.")
                note = page.add_rect_annot(box) if shape == "box" else page.add_circle_annot(box)
            note.set_border(width=2)
            note.set_colors(stroke=color, fill=color if shape == "arrow" else None)
            note.update()

    # ----- pictures -----

    def add_picture(self, number, path, box):
        """Place an image file inside box, or 150 wide from box's corner if box has no size."""
        data, turned, wide, high = _read_picture(path)
        with self._change(number) as page:
            if box.width < 8 or box.height < 8:
                scale = min(150 / wide, (page.rect.width - 10) / wide, (page.rect.height - 10) / high)
                w, h = wide * scale, high * scale
                x = max(0, min(box.x0, page.rect.width - w))
                y = max(0, min(box.y0, page.rect.height - h))
                box = pymupdf.Rect(x, y, x + w, y + h)
            page.insert_image(box, stream=data, rotate=turned)
        return box

    def pictures(self, number):
        """The pictures that can be moved. Not a scan of the page, nor pictures inside larger drawings."""
        page = self.doc[number]
        uses = {}
        for info in page.get_image_info(xrefs=True):
            uses.setdefault(info["xref"], []).append(info)
        found, code = [], page.read_contents()
        images = page.get_images(full=True)
        for xref, infos in uses.items():
            names = {i[7] for i in images if i[0] == xref and not i[9]}  # one picture can have several names
            drawn = sorted((use.start(), name, place) for name in names
                           for place, use in enumerate(_shown(name).finditer(code)))
            if len(infos) != len(drawn):
                continue
            for info, (_, name, place) in zip(infos, drawn):
                rect = pymupdf.Rect(info["bbox"])
                if not rect.is_empty and abs(rect & page.rect) < 0.85 * abs(page.rect):
                    found.append(Picture(rect, name, place, pymupdf.Matrix(info["transform"])))
        return found

    def move_picture(self, number, picture, box):
        """Move or resize a picture. Returns a note for the user, or ""."""
        with self._change(number) as page:
            before = _look(page, picture.rect)
            _take_out(page, picture)
            _put_back(page, picture, picture.rect)
            now = _look(page, picture.rect)
            differ = sum(abs(a - b) > 40 for a, b in zip(before, now)) > 0.01 * len(now)
            if differ or picture.rect != box:
                last = max(p.place for p in self.pictures(number) if p.name == picture.name)
                _take_out(page, Picture(picture.rect, picture.name, last, picture.shape))
                _put_back(page, picture, box)
            self.ocr.pop(number, None)
        return ("Moved. Parts of this picture were cropped or covered before and may show now. Press Undo to go back."
                if differ else "")

    def replace_picture(self, number, picture, path):
        data, turned, _, _ = _read_picture(path)
        with self._change(number) as page:
            listed, names = _listed(self.doc, number), {i[7] for i in page.get_images(full=True)}
            page.insert_image(picture.rect, stream=data, rotate=turned)
            new = next(p for p in self.pictures(number) if p.name not in names)
            _take_out(page, new)
            # Draw it where the old one was drawn, so text on top stays on top.
            turn = _in_file(page, new.shape) * ~_in_file(page, picture.shape)
            numbers = " ".join(f"{v:.6f}" for v in turn)
            _take_out(page, picture, f"q {numbers} cm /{new.name} Do Q".encode())
            _unlist(self.doc, [number], listed)
            self.ocr.pop(number, None)

    def delete_picture(self, number, picture):
        with self._change(number) as page:
            self._drop_picture(number, page, picture)

    def _drop_picture(self, number, page, picture):
        listed = _listed(self.doc, number)
        _take_out(page, picture)
        _unlist(self.doc, [number], listed)
        self.ocr.pop(number, None)

    # ----- every page -----

    def watermark(self, text, color):
        """Large see-through words across every page."""
        text = " ".join(text.split())
        if not text:
            raise PdfError("Type the words for the watermark.")
        with self._change() as doc:
            font, _ = _pick_font(doc[0], Unit(pymupdf.Rect(), "", pymupdf.Point(), 11, font="Helvetica", scan=True), text)
            for page in doc:
                w, h = page.rect.width, page.rect.height
                size = min(0.75 * math.hypot(w, h) / font.text_length(text, 1), h / 5)
                middle = pymupdf.Point(w / 2, h / 2)
                writer = pymupdf.TextWriter(page.rect)
                writer.append((w / 2 - font.text_length(text, size) / 2, h / 2 + size * 0.35), text, font=font, fontsize=size)
                page.wrap_contents()
                writer.write_text(page, color=color, opacity=0.25,
                                  morph=(middle, pymupdf.Matrix(math.degrees(math.atan2(h, w)))))
                # Keep it apart from the page's own text, so that text can still be edited.
                own, form = page.get_contents()[-1], doc.get_new_xref()
                parts = " ".join(f"/{k} {doc.xref_get_key(page.xref, 'Resources/' + k)[1]}" for k in ("Font", "ExtGState"))
                area = " ".join(f"{v:g}" for v in page.mediabox)
                doc.update_object(form, f"<</Type/XObject/Subtype/Form/BBox[{area}]/Resources<<{parts}>>>>")
                doc.update_stream(form, doc.xref_stream(own))
                _set(doc, page.xref, f"Resources/XObject/OpeMark{form}", f"{form} 0 R")
                doc.update_stream(own, f"\nq /OpeMark{form} Do Q\n".encode())

    def number_pages(self, style, place, start=1):
        """style holds {n} and {all}; place is like "bottom right". Returns a note for the user, or ""."""
        covered = []
        with self._change() as doc:
            count = doc.page_count
            font = pymupdf.Font("helv")
            for i, page in enumerate(doc):
                text = style.format(n=start + i, all=start + count - 1)
                wide = font.text_length(text, 10)
                x = 36 if "left" in place else page.rect.width - 36 - wide if "right" in place else (page.rect.width - wide) / 2
                y = 32 if "top" in place else page.rect.height - 24
                if any(pymupdf.Rect(x, y - 8, x + wide, y + 2).intersects(w[:4]) for w in _straight_words(page)):
                    covered.append(str(i + 1))
                page.insert_text((x, y), text, fontsize=10, fontname="helv")
        return (f"Check page {', '.join(covered[:8])}{' and more' * (len(covered) > 8)}: "
                "the number is on top of other text." if covered else "")

    # ----- blacking out -----

    def black_out(self, number, box):
        """Remove everything inside box from the file and paint it black. Returns a warning, or ""."""
        warnings = []
        with self._change(number) as page:
            box = pymupdf.Rect(box).normalize() & page.rect
            if box.is_empty or box.width < 2 or box.height < 2:
                raise PdfError("Drag a box over what you want to black out.")
            _drop_spoken_text(self.doc, page)
            listed = _listed(self.doc, number)
            covered, strips, paint, words = Counter(), [], [box], []
            with _watermark_aside(page, box):
                for line in _letter_boxes(page):
                    inside = [abs(r & box) >= 0.2 * abs(r) for _, r, _ in line]
                    hit = [letter for letter, yes in zip(line, inside) if yes]
                    if hit:
                        covered.update(c for c, _, _ in hit if not c.isspace())
                        for yes, run in itertools.groupby(zip(line, inside), key=lambda pair: pair[1]):
                            if yes:  # one strip for neighbours, as removing letters one by one is slow
                                strips.append(_around_boxes([strip for (_, _, strip), _ in run]))
                        paint.append(_around_boxes([r for _, r, _ in hit]) + (-0.5, -0.5, 0.5, 0.5))
                        words.append("".join(c for c, _, _ in hit).strip())
                for letter, middle in _slanted_letters(page):
                    if middle in box:
                        covered[letter] += 1
                        strips.append(pymupdf.Rect(middle, middle) + (-0.3, -0.3, 0.3, 0.3))
                words += [str(w.field_value) for w in page.widgets() if w.rect.intersects(box)]
                before = _letters(page)
                near = _drawings_outside(page, box)

                if self.doc.xref_get_key(self.doc.pdf_catalog(), "AcroForm/XFA")[0] != "null":
                    _set(self.doc, self.doc.pdf_catalog(), "AcroForm/XFA", "null")  # a second copy of all answers
                _delete_fields(self.doc, page, box)
                note = page.first_annot
                while note:
                    note = page.delete_annot(note) if pymupdf.Rect(note.rect).intersects(box) else note.next
                for link in page.get_links():
                    if link["from"].intersects(box):
                        page.delete_link(link)

                if strips:
                    for strip in strips:
                        page.add_redact_annot(strip, fill=False, cross_out=False)
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                          text=pymupdf.PDF_REDACT_TEXT_REMOVE)
                for area in paint:
                    page.add_redact_annot(area, fill=False, cross_out=False)
                # Text on a layer that is switched off cannot be seen above, so then take all text in the box.
                text = pymupdf.PDF_REDACT_TEXT_REMOVE if self.doc.get_ocgs() else pymupdf.PDF_REDACT_TEXT_NONE
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS, text=text,
                                      graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)

                # Outlines count as larger than they look, so those inside the box need a little more room.
                drawn = [d for d in page.get_drawings() if _inside(d["rect"], box)]
                if drawn:
                    for d in drawn:
                        more = 11 * (d["width"] or 0) + 1
                        page.add_redact_annot(d["rect"] + (-more, -more, more, more), fill=False, cross_out=False)
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, text=pymupdf.PDF_REDACT_TEXT_NONE,
                                          graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)

                if any(abs(r & box) >= 0.2 * abs(r) for line in _letter_boxes(page) for c, r, _ in line if not c.isspace()):
                    raise PdfError("The text there could not be removed safely, so nothing was changed.")
            # Nor may anything be hidden, but still in the file, where the black goes past the box.
            if any(abs(r & area) >= 0.5 * abs(r)
                   for area in paint for line in _letter_boxes(page) for c, r, _ in line if not c.isspace()):
                raise PdfError("The text there could not be removed safely, so nothing was changed.")
            if before - covered - _letters(page):
                warnings.append("A few letters right next to the box were removed as well.")
            if near - _drawings_outside(page, box):
                warnings.append("A small drawing right next to the box was removed as well.")
            if any(_shows_under(d, box) for d in page.get_drawings()):
                warnings.append("Part of a drawing lies under the box and is hidden but still in the file. To remove it, "
                                "press Undo and make the box cover the whole drawing.")
            for area in paint:
                page.draw_rect(area, color=None, fill=(0, 0, 0))
            for key in ("Thumb", "PieceInfo"):  # small previews and other programs' private copies
                self.doc.xref_set_key(page.xref, key, "null")
            self.doc.xref_set_key(self.doc.pdf_catalog(), "PieceInfo", "null")
            _unlist(self.doc, range(self.doc.page_count), listed)
            self.ocr[number] = [u for u in self.ocr.get(number, []) if not u.rect.intersects(box)]
            warnings += self._still_mentioned(number, words)
        return " ".join(warnings)

    def _still_mentioned(self, number, words):
        """Warn where the same words can still be read."""
        words, found, places, pages = _words(" ".join(words)), set(), [], []

        def seen(text):
            same = words & _words(text)
            found.update(same)
            return bool(same)
        for i, page in enumerate(self.doc if words else []):
            if seen(" ".join([page.get_text()] + [str(w.field_value) for w in page.widgets()])):
                pages.append(str(i + 1))
        if pages:
            places.append(f"on page {', '.join(pages[:8])}" + (" and more" if len(pages) > 8 else ""))
        if seen(" ".join(mark[1] for mark in self.doc.get_toc())):
            places.append("in the bookmarks")
        if seen(" ".join(str(v) for v in (self.doc.metadata or {}).values()) + " " + self.doc.get_xml_metadata()):
            places.append("in the document's title or properties")
        notes = []
        if places:
            notes.append(f"Still readable {' and '.join(places)}: {', '.join(sorted(found)[:8])}. "
                         "Black out those too if they are private.")
        if self.doc.embfile_count():
            notes.append("This PDF has files attached to it, which were not checked and may hold the same details.")
        return notes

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
        if other.protected and not self.copy_protected:
            return count, "The added file had a password, but the copy you save will not."
        return count, ""

    # ----- saving -----

    @property
    def copy_protected(self):
        """Will a saved copy ask for a password?"""
        return self.protected if self.lock is None else bool(self.lock)

    def set_password(self, new, owner=""):
        """Give saved copies a new password, or none if new is empty."""
        if len(new.encode()) > 40:
            raise PdfError("That password is too long. Use 40 characters or fewer.")
        if not self.owner:
            check = pymupdf.open(stream=self.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP))
            if not check.authenticate(owner) & 4:
                raise NeedsPassword("That password is not right." if owner else
                                    "Only the owner password can change or remove this file's protection.")
        with self._change():
            self.lock = new
            self.owner = True

    def save(self, path):
        self._write(path, self.doc)
        self.saved = self.steps

    def save_smaller(self, path, dots):
        """Save a copy with pictures reduced to this many dots per inch. Returns (size before, new size)."""
        normal = _compact(self.doc, self.password)
        before = max(self.size, len(normal))  # pictures may have been added since it was opened
        try:
            small = _load(normal, self.password)
            _shrink_pictures(small, dots)
            versions = [_load(normal, self.password)] + [small] * _looks_like(self.doc, small)
            data = min((self._locked(_compact(doc, self.password), use_objstms=1) for doc in versions), key=len)
            again = _load(data, self.password if self.lock is None else self.lock)
            same = again.page_count == self.doc.page_count and all(
                a.get_text() == b.get_text() for a, b in zip(self.doc, again))
        except Exception as e:
            raise PdfError(f"This file could not be made smaller, so nothing was saved. ({e})") from e
        if not same:
            raise PdfError("The smaller copy lost some text, so nothing was saved.")
        if len(data) > 0.95 * before:
            raise PdfError("This file is already about as small as it can be, so nothing was saved.")
        self._put(path, data)
        return before, len(data)

    def _locked(self, data, **options):
        """Give finished data the protection chosen for saved copies."""
        if self.lock is None and not options:
            return data
        how = dict(encryption=pymupdf.PDF_ENCRYPT_KEEP)
        if self.lock is not None:
            how = dict(encryption=pymupdf.PDF_ENCRYPT_NONE)
        if self.lock:
            how = dict(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=self.lock, owner_pw=self.lock, permissions=-1)
        return _load(data, self.password).tobytes(garbage=4, deflate=True, **how, **options)

    def save_pictures(self, pages, folder, kind, dots):
        """Save pages as png or jpg files in a new folder inside folder. Returns the new folder."""
        name = os.path.splitext(os.path.basename(self.path))[0]
        try:
            for n in itertools.count(1):
                new = os.path.join(folder, f"{name}-pictures" + (f" ({n})" if n > 1 else ""))
                if not os.path.exists(new):
                    break
            os.mkdir(new)
            for number in pages:
                page = self.doc[number]
                most = 72 * 12000 / max(page.rect.width, page.rect.height)  # a huge plan could fill the memory
                pix = page.get_pixmap(dpi=max(1, round(min(dots, most))), alpha=False)
                data = pix.tobytes("png") if kind == "png" else pix.tobytes("jpeg", jpg_quality=90)
                with open(os.path.join(new, f"{name}-page-{number + 1:0{len(str(self.doc.page_count))}}.{kind}"), "wb") as f:
                    f.write(data)
        except OSError as e:
            raise PdfError(f"Could not save there: {e.strerror or e}") from e
        return new

    def extract(self, pages, path):
        """Save only these pages as a new PDF, with the same protection."""
        part = _load(self.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP), self.password)
        try:
            _arrange(part, pages)
        except Exception as e:
            raise PdfError(f"Those pages could not be extracted. ({e})") from e
        self._write(path, part)

    def _write(self, path, doc):
        self._put(path, self._locked(_compact(doc, self.password)))

    def _put(self, path, data):
        _refuse_original(path, self.sources)
        _write_file(path, data)


def _refuse_original(path, sources):
    for source in sources:
        if os.path.exists(path) and os.path.exists(source) and os.path.samefile(path, source):
            raise PdfError("That is the original file. Choose another name so the original is kept.")


def _write_file(path, data):
    """Write all of it or nothing."""
    path = os.fspath(path)
    temp = None
    try:
        handle, temp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
        with os.fdopen(handle, "wb") as f:
            f.write(data)
        os.replace(temp, path)
    except OSError as e:
        if temp:
            with contextlib.suppress(OSError):
                os.remove(temp)
        raise PdfError(f"Could not save there: {e.strerror or e}. Is the file open in another program?") from e


def pictures_to_pdf(paths, path, sources=()):
    """Make a new PDF with each picture on an A4 page of its own, never over one of the sources."""
    _refuse_original(path, sources)
    doc = pymupdf.open()

    def page_for(wide, high):
        w, h = (595, 842) if high >= wide else (842, 595)
        times = min(w / wide, h / high, 1)  # small pictures are not blown up
        x, y = (w - wide * times) / 2, (h - high * times) / 2
        return doc.new_page(width=w, height=h), pymupdf.Rect(x, y, w - x, h - y)
    for file in paths:
        try:
            if os.path.splitext(file)[1].lower() in (".tif", ".tiff"):  # can hold several pages
                many = pymupdf.open(file)
                if many.page_count > 1:
                    many = pymupdf.open(stream=many.convert_to_pdf())
                    for i in range(many.page_count):
                        page, box = page_for(many[i].rect.width, many[i].rect.height)
                        page.show_pdf_page(box, many, i)
                    continue
            data, turned, wide, high = _read_picture(file)
        except PdfError as e:
            raise PdfError(f"{os.path.basename(file)}: {e}") from e
        except Exception as e:
            raise PdfError(f"{os.path.basename(file)}: That file is not a picture this app can read.") from e
        page, box = page_for(wide, high)
        page.insert_image(box, stream=data, rotate=turned)
    _write_file(path, doc.tobytes(garbage=4, deflate=True))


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
        _set(doc, xref, "MK/R", str(((int(angle) if kind == "int" else 0) - turn) % 360))
    # remove_rotation() misplaces most kinds of notes and marks, so take them off the page and turn them here.
    notes = [x for x, kind, _ in page.annot_xrefs() if kind not in (pymupdf.PDF_ANNOT_WIDGET, pymupdf.PDF_ANNOT_LINK)]
    if notes:
        rest = [x for x, _, _ in page.annot_xrefs() if x not in notes]
        doc.xref_set_key(page.xref, "Annots", "[" + " ".join(f"{x} 0 R" for x in rest) + "]")
        page = doc.reload_page(page)
    moved = ~page.remove_rotation()
    if notes:
        _turn_notes(doc, notes, moved)
        rest = [x for x, _, _ in page.annot_xrefs()]
        doc.xref_set_key(page.xref, "Annots", "[" + " ".join(f"{x} 0 R" for x in rest + notes) + "]")
        page = doc.reload_page(page)
    box = " ".join(f"{v:g}" for v in page.mediabox)
    doc.xref_set_key(page.xref, "CropBox", f"[{box}]")  # or one inherited from the document applies


def _numbers(text):
    return [float(n) for n in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", text)]


def _turn_notes(doc, notes, moved):
    """Move notes and marks the way the page content was moved, together with how they look."""
    turn = pymupdf.Matrix(moved.a, moved.b, moved.c, moved.d, 0, 0)
    looks = set()
    for xref in notes:
        for key in ("QuadPoints", "L", "Vertices", "CL", "InkList"):
            kind, value = doc.xref_get_key(xref, key)
            if kind == "array":
                parts = re.findall(r"\[([^\[\]]*)\]", value)
                new = []
                for part in parts:
                    n = _numbers(part)
                    new.append("[" + " ".join(f"{v:g}" for p in zip(n[::2], n[1::2]) for v in pymupdf.Point(p) * moved) + "]")
                doc.xref_set_key(xref, key, f"[{' '.join(new)}]" if key == "InkList" else new[0])
        x0, y0, x1, y1 = _numbers(doc.xref_get_key(xref, "Rect")[1])
        flags = doc.xref_get_key(xref, "F")
        if flags[0] == "int" and int(flags[1]) & 16:  # always drawn upright, hanging from its top left corner
            corner = pymupdf.Point(min(x0, x1), max(y0, y1)) * moved
            new = (corner.x, corner.y - abs(y1 - y0), corner.x + abs(x1 - x0), corner.y)
        else:
            a, b = pymupdf.Point(x0, y0) * moved, pymupdf.Point(x1, y1) * moved
            new = (min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y))
            kind, look = doc.xref_get_key(xref, "AP/N")
            if kind == "xref" and look not in looks:
                looks.add(look)
                look = int(look.split()[0])
                kind, old = doc.xref_get_key(look, "Matrix")
                old = pymupdf.Matrix(*_numbers(old)) if kind == "array" else pymupdf.Matrix(1, 1)
                doc.xref_set_key(look, "Matrix", "[" + " ".join(f"{v:g}" for v in old * turn) + "]")
        doc.xref_set_key(xref, "Rect", "[" + " ".join(f"{v:g}" for v in new) + "]")


def _delete_fields(doc, page, box=None):
    """Delete the page's form fields, or those touching box, with any answer no page shows any more."""
    widget = page.first_widget
    while widget:
        if box is not None and not widget.rect.intersects(box):
            widget = widget.next
            continue
        kind, parent = doc.xref_get_key(widget.xref, "Parent")
        widget = page.delete_widget(widget)
        for _ in range(50):  # a damaged file could loop
            if kind != "xref":
                break
            xref = int(parent.split()[0])
            left = doc.xref_get_key(xref, "Kids")
            if left[0] == "array" and re.search(r"\d+ 0 R", left[1]):
                break
            above = doc.xref_get_key(xref, "Parent")
            holder, key = (int(above[1].split()[0]), "Kids") if above[0] == "xref" else (doc.pdf_catalog(), "AcroForm/Fields")
            listed = doc.xref_get_key(holder, key)
            if listed[0] == "xref":
                holder = int(listed[1].split()[0])
                fields = doc.xref_object(holder, compressed=True)
                doc.update_object(holder, re.sub(rf"\b{xref} 0 R", "", fields))
            elif listed[0] == "array":
                _set(doc, holder, key, re.sub(rf"\b{xref} 0 R", "", listed[1]))
            doc.update_object(xref, "<<>>")
            kind, parent = above


def _set(doc, xref, path, value):
    """Like xref_set_key, but also when parts of the path are kept in objects of their own."""
    *above, _ = path.split("/")
    for i in range(len(above)):
        kind, target = doc.xref_get_key(xref, "/".join(above[:i + 1]))
        if kind == "xref":
            return _set(doc, int(target.split()[0]), path.split("/", i + 1)[-1], value)
    doc.xref_set_key(xref, path, value)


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


def _unlist(doc, pages, lost):
    """Some files list every picture for every page, which would keep removed ones in the file."""
    for i in pages:
        both = _listed(doc, i) & lost
        if both and both - {im["xref"] for im in doc[i].get_image_info(xrefs=True)}:
            doc[i].clean_contents()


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
        _unlist(doc, set(order), lost)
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
            _delete_fields(doc, page)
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


def _shrink_pictures(doc, dots):
    how = pymupdf.mupdf.PdfImageRewriterOptions()
    for kind in ("color_lossy", "color_lossless", "gray_lossy", "gray_lossless"):
        for name, value in [("recompress_method", pymupdf.mupdf.FZ_RECOMPRESS_JPEG),
                            ("recompress_quality", "80" if dots > 120 else "65"),
                            ("subsample_method", pymupdf.mupdf.FZ_SUBSAMPLE_BICUBIC),  # the other one only halves
                            ("subsample_threshold", round(dots * 1.1)), ("subsample_to", dots)]:
            setattr(how, f"{kind}_image_{name}", value)
    # Pure black and white scans keep every dot: with fewer, small letters cannot be read.
    how.bitonal_image_recompress_method = pymupdf.mupdf.FZ_RECOMPRESS_FAX
    # Print (CMYK) photos come out spoiled, so they are disguised as a kind that is left alone.
    aside = {}
    for page in doc:
        for xref, *_, coding, _ in page.get_images(full=True):
            if xref not in aside and coding == "DCTDecode" and doc.extract_image(xref)["colorspace"] == 4:
                aside[xref] = [(key, doc.xref_get_key(xref, key)[1]) for key in ("Mask", "SMask")]
                doc.xref_set_key(xref, "SMask", "null")
                doc.xref_set_key(xref, "Mask", "[0 0 0 0 0 0 0 0]")
    doc.rewrite_images(options=how)
    for xref, keys in aside.items():
        for key, value in keys:
            doc.xref_set_key(xref, key, value)


def _looks_like(one, two):
    """Do all pages look the same from a distance? Lost detail is fine, changed colours are not."""
    for a, b in zip(one, two):
        if a.get_images():
            a, b = (page.get_pixmap(dpi=24, alpha=False).samples for page in (a, b))
            if len(a) != len(b) or sum(abs(x - y) > 60 for x, y in zip(a, b)) > 0.002 * len(a):
                return False
    return True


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
