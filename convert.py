# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""Turns an open PDF into a Word or Excel file. No window code here."""
import contextlib
import functools
import io
import re
import statistics
import unicodedata
import winreg
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape, quoteattr

import pymupdf

from editor import TEXT_FLAGS, PdfError, Unit, _around, _key, _refuse_original, _write_file

BULLET = re.compile(r"^(?:[•◦▪‣●○■–-]|\(?(?:\d{1,3}|[a-zA-Z])[.)])\s")


# ---------- reading a page ----------

@dataclass
class Phrase:
    """Text on one line, with no wide gap in it."""
    units: list

    def __post_init__(self):
        self.rect = _around(self.units)
        self.size = max(u.size for u in self.units)
        self.y = self.units[0].origin.y
        self.bold = all(_bold(u) for u in self.units)

    @property
    def runs(self):
        """[(unit, its text with the space before it)]"""
        found = []
        for before, unit in zip([None, *self.units], self.units):
            space = " " if before and unit.rect.x0 - before.rect.x1 > 0.1 * unit.size else ""
            text = (unit.sign.text if unit.sign else "") + unit.text
            text = "".join(unicodedata.normalize("NFKC", c) if "\ufb00" <= c <= "\ufb06" else c for c in text)
            found.append((unit, space + text.replace("\u00ad", "")))
        return found

    @property
    def text(self):
        return "".join(text for _, text in self.runs)


@dataclass
class Text:
    """A paragraph. Each line is a Phrase, or several with tabs between them."""
    lines: list
    breaks: list = field(default_factory=list)  # for every line but the first: was a new line meant?
    align: str = "left"
    left: float = None  # where its column starts, if the page has columns

    @property
    def rect(self):
        return _around([p for line in self.lines for p in line])


@dataclass
class Cell:
    row: int
    col: int
    rect: pymupdf.Rect
    phrases: list
    rows: int = 1
    cols: int = 1


@dataclass
class Table:
    rect: pymupdf.Rect
    xs: list  # column edges
    ys: list  # row edges
    cells: list
    ruled: bool
    left: float = None

    def grid(self):
        """The texts for Excel, row by row."""
        wide, found = len(self.xs) - 1, []
        for r in range(len(self.ys) - 1):
            cells = [c for c in self.cells if c.row == r]
            if len(cells) == 1 and cells[0].cols == wide > 1:  # not a row of the table, but writing inside its frame
                for line in _rows(cells[0].phrases):
                    texts = [p.text for p in line]
                    found.append(texts[:wide - 1] + [" ".join(texts[wide - 1:])] if len(texts) >= wide
                                 else texts + [""] * (wide - len(texts)))
                continue
            row = [""] * wide
            for cell in cells:
                row[cell.col] = _plain(cell.phrases)
            found.append(row)
        return found


@dataclass
class Image:
    rect: pymupdf.Rect
    data: bytes
    kind: str
    left: float = None
    behind: bool = False  # there is text on it, or a table around it


def _bold(unit):
    return bool(unit.flags & pymupdf.TEXT_FONT_BOLD) or "bold" in unit.font.lower()


def _fields(page):
    """What was filled in on a form, as if it were printed."""
    found = []
    for w in page.widgets():
        value = w.field_value
        if w.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON):
            value = "\u2612" if value not in (None, False, "", "Off") else "\u2610"
        elif w.field_type in (pymupdf.PDF_WIDGET_TYPE_BUTTON, pymupdf.PDF_WIDGET_TYPE_SIGNATURE):
            continue
        lines = str(value or "").splitlines()
        size = w.text_fontsize or min(12, 0.7 * w.rect.height)
        top = w.rect.y0 if len(lines) > 1 else (w.rect.y0 + w.rect.y1 - 1.2 * size) / 2
        for i, line in enumerate(lines):
            if line.strip():
                y = top + 1.2 * size * i
                rect = pymupdf.Rect(w.rect.x0 + 2, y, max(w.rect.x0 + 3, min(w.rect.x1, w.rect.x0 + 2 + size * len(line) / 2)),
                                    y + 1.2 * size)
                found.append(Unit(rect, line.strip(), pymupdf.Point(rect.x0, y + size), size, font="Arial"))
    return found


def _same_row(a, b):
    return min(a.y1, b.y1) - max(a.y0, b.y0) > 0.5 * min(a.height, b.height)


def _rows(units):
    """Units, or phrases, that stand side by side, from top to bottom."""
    rows = []
    for unit in sorted(units, key=lambda u: (u.rect.y0 + u.rect.y1, u.rect.x0)):
        if rows and _same_row(rows[-1][0].rect, unit.rect):
            rows[-1].append(unit)
        else:
            rows.append([unit])
    return [sorted(row, key=lambda u: u.rect.x0) for row in rows]


def _phrases(units):
    found = []
    for row in _rows(units):
        parts = [[row[0]]]
        for before, unit in zip(row, row[1:]):
            bullet = len(parts[-1]) == 1 and BULLET.match(before.text + " ")
            if unit.rect.x0 - before.rect.x1 > max(before.size, unit.size) * (2.5 if bullet else 1):
                parts.append([])
            parts[-1].append(unit)
        found += map(Phrase, parts)
    return found


def _plain(phrases):
    return "\n".join(" ".join(p.text for p in row) for row in _rows(phrases)) if phrases else ""


def _cut(unit, edges):
    """Split a unit where a table line runs through it, at the nearest space."""
    words = unit.text.split(" ")
    if len(words) < 2 or not any(unit.rect.x0 + 1 < x < unit.rect.x1 - 1 for x in edges):
        return [unit]
    known = sum(unit.widths.get(c, 0.5) for w in words for c in w) * unit.size
    space = max(0, (unit.rect.width - known) / (len(words) - 1))
    parts, x = [], unit.rect.x0
    for word in words:
        end = x + sum(unit.widths.get(c, 0.5) for c in word) * unit.size
        here = sum(edge < (x + end) / 2 for edge in edges)
        if parts and parts[-1][0] == here:
            parts[-1][2] = end
            parts[-1][3].append(word)
        else:
            parts.append([here, x, end, [word]])
        x = end + space
    return [Unit(pymupdf.Rect(x0, unit.rect.y0, x1, unit.rect.y1), " ".join(text), pymupdf.Point(x0, unit.origin.y),
                 unit.size, unit.color, unit.font, unit.flags, sign=unit.sign if i == 0 else None)
            for i, (_, x0, x1, text) in enumerate(parts) if " ".join(text).strip()]


def _merge(values, near):
    found = []
    for v in sorted(values):
        if not found or v - found[-1] > near:
            found.append(v)
    return found


def _ruled_tables(page, units):
    """Tables with lines around their cells. Returns (tables, units outside them)."""
    with contextlib.redirect_stdout(io.StringIO()):  # it prints an advert
        found = page.find_tables().tables
    tables = []
    for t in found:
        boxes = [pymupdf.Rect(c) for c in t.cells if c]
        xs = _merge([x for b in boxes for x in (b.x0, b.x1)], 2)
        ys = _merge([y for b in boxes for y in (b.y0, b.y1)], 2)
        if len(xs) < 3 or len(ys) < 3:
            continue
        whole, inside, outside = pymupdf.Rect(t.bbox), [], []
        for u in units:
            middle = (u.rect.tl + u.rect.br) / 2
            if middle in whole:
                inside += _cut(u, [x for b in boxes if b.y0 < middle.y < b.y1 for x in (b.x0, b.x1)])
            else:
                outside.append(u)
        cells = []
        for b in boxes:
            mine = [u for u in inside if (u.rect.tl + u.rect.br) / 2 in b]
            inside = [u for u in inside if u not in mine]
            row, col = _nearest(ys, b.y0), _nearest(xs, b.x0)
            cells.append(Cell(row, col, b, _phrases(mine), max(1, _nearest(ys, b.y1) - row), max(1, _nearest(xs, b.x1) - col)))
        if inside or not any(sum(bool(c.phrases) for c in cells if c.row == r) > 1 for r in range(len(ys))):
            continue  # some text is in none of its cells, or it is only a frame
        tables.append(_split_rows(Table(whole, xs, ys, cells, True)))
        units = outside
    return tables, units


def _split_rows(table):
    """Give each amount a row of its own where one box holds several, each beside its own text."""
    r = 0
    while r < len(table.ys) - 1:
        cells = [c for c in table.cells if c.row == r and c.rows == 1]
        tops = None
        for cell in cells:
            lines = _rows(cell.phrases)
            if len(lines) > 1 and all(len(line) == 1 and _value(line[0].text) for line in lines) and all(
                    any(_same_row(line[0].rect, p.rect) for c in cells if c is not cell for p in c.phrases) for line in lines):
                tops = [line[0].rect.y0 for line in lines]
                break
        if tops:
            words = [p.rect for c in cells for p in c.phrases]
            edges = [(max([w.y1 for w in words if w.y0 < top - 3], default=top) + top) / 2 for top in tops[1:]]
            for c in table.cells:
                if c.row > r:
                    c.row += len(edges)
                elif c.row + c.rows > r and c not in cells:
                    c.rows += len(edges)
            bounds = [table.ys[r], *edges, table.ys[r + 1]]
            table.cells = [c for c in table.cells if c not in cells] + [
                Cell(r + i, c.col, pymupdf.Rect(c.rect.x0, top, c.rect.x1, bottom),
                     [p for p in c.phrases if top <= (p.rect.y0 + p.rect.y1) / 2 < bottom], 1, c.cols)
                for c in cells for i, (top, bottom) in enumerate(zip(bounds, bounds[1:]))]
            table.ys[r + 1:r + 1] = edges
            r += len(edges)
        r += 1
    return table


def _nearest(values, v):
    return min(range(len(values)), key=lambda i: abs(values[i] - v))


def _columns(rows):
    """[[x0, x1]] of the columns that these rows of phrases share."""
    columns = []
    for row in sorted(rows, key=len, reverse=True):
        for p in row:
            hits = [c for c in columns if p.rect.x0 < c[1] and p.rect.x1 > c[0]]
            if not hits:
                columns.append([p.rect.x0, p.rect.x1])
            elif len(hits) == 1:
                hits[0][:] = min(hits[0][0], p.rect.x0), max(hits[0][1], p.rect.x1)
    columns.sort()
    i = 0
    while i + 1 < len(columns):  # a heading can stand beside its numbers instead of over them
        a, b = columns[i], columns[i + 1]
        if not any(len({_column([a, b], p) for p in row if p.rect.x0 < b[1] and p.rect.x1 > a[0]}) > 1 for row in rows):
            columns[i:i + 2] = [[a[0], b[1]]]
        else:
            i += 1
    return columns


def _column(columns, phrase):
    for i, (x0, x1) in enumerate(columns):
        if phrase.rect.x0 < x1 and phrase.rect.x1 > x0:
            return i
    return _nearest([(a + b) / 2 for a, b in columns], (phrase.rect.x0 + phrase.rect.x1) / 2)


def _open_table(rows):
    """A Table made of rows of phrases that line up, or None if they are something else."""
    columns = _columns(rows)
    if len(columns) < 2:
        return None
    lines = []  # [{column: phrases}]
    last = None
    for row in rows:
        cells = {}
        for p in row:
            cells.setdefault(_column(columns, p), []).append(p)
        if len(row) == 1 and last and row[0].rect.y1 - last[0].rect.y1 < 1.4 * row[0].size:
            col = next(iter(cells))
            above = lines[-1].get(col)
            if above and above[-1].rect.width > 0.7 * (columns[col][1] - columns[col][0]):
                above.append(row[0])  # the rest of a long text in that cell
                last = row
                continue
        lines.append(cells)
        last = row
    shared = sum(sum(col in line for line in lines) > 1 for col in range(len(columns)))
    wide = [col for col in range(len(columns))
            if statistics.median([len(p.text) for row in rows for p in row if _column(columns, p) == col] or [0]) > 24]
    if len(lines) < 2 or shared < 2 or len(wide) > 1:
        return None  # columns of writing are not a table
    whole = _around([p for row in rows for p in row])
    xs = [whole.x0] + [(a[1] + b[0]) / 2 for a, b in zip(columns, columns[1:])] + [whole.x1]
    boxes = [_around([p for ps in line.values() for p in ps]) for line in lines]
    ys = [whole.y0] + [(a.y1 + b.y0) / 2 for a, b in zip(boxes, boxes[1:])] + [whole.y1]
    return Table(whole, xs, ys, [
        Cell(i, j, pymupdf.Rect(xs[j], ys[i], xs[j + 1], ys[i + 1]), line.get(j, []))
        for i, line in enumerate(lines) for j in range(len(columns))], False)


def _open_tables(phrases):
    """Tables without boxes: neighbouring rows with things side by side. Returns (tables, phrases outside them)."""
    groups, group = [], []
    for row in _rows(phrases):
        if group and row[0].rect.y0 - group[-1][0].rect.y1 > 2.5 * row[0].size:
            groups.append(group)
            group = []
        group.append(row)
    groups.append(group)
    tables, rest = [], []
    for group in groups:
        run = []
        for row in [*group, None]:
            near = row and run and row[0].rect.y1 - run[-1][0].rect.y1 < 1.4 * row[0].size
            if row and (len(row) > 1 or near):
                run.append(row)
                continue
            tail = []
            while run and len(run[-1]) == 1 and not (len(run) > 1 and _continues(run)):
                tail.insert(0, run.pop())
            table = _open_table(run) if len(run) > 1 else None
            if table:
                tables.append(table)
            else:
                rest += [p for r in run for p in r]
            rest += [p for r in [*tail, row or []] for p in r]
            run = []
    return tables, rest


def _continues(run):
    """Is the last line, alone in its row, the end of a text in the table row above?"""
    last = run[-1][0]
    above = [p for p in run[-2] if abs(p.rect.x0 - last.rect.x0) < 1]
    return bool(above) and len(run[-2]) > 1 and above[0].rect.width > last.rect.width


def _tables(page, units):
    """All tables on a page. Returns (tables, phrases outside them)."""
    ruled, outside = _ruled_tables(page, units)
    everything = _open_tables(_phrases(units))[0]
    for t in ruled:  # lines are sometimes drawn around a part of the table only
        for o in everything:
            if o.rect.intersects(t.rect) and len(o.xs) == len(t.xs) and (o.rect.y1 > t.rect.y1 + 6 or o.rect.y0 < t.rect.y0 - 6):
                ruled = [r for r in ruled if r is not t]
                outside += [u for c in t.cells for p in c.phrases for u in p.units]
                break
    tables, phrases = _open_tables(_phrases(outside))
    return ruled + tables, phrases


def _is_split(line, following):
    """Does the line end in the middle of a word?"""
    return bool(re.search(r"[^\W\d_]-$", line)) and following[:1].islower()


def _paragraphs(phrases, right=None):
    """Join lines that belong together into Text."""
    groups = []
    for p in sorted(phrases, key=lambda p: (p.rect.y0 + p.rect.y1, p.rect.x0)):
        best = None
        for g in groups:
            last, step = g[-1], p.y - g[-1].y
            size = max(p.size, last.size)
            if (0.5 * size < step < 1.8 * size and abs(p.size - last.size) < 0.1 * size and p.bold == last.bold
                    and (abs(p.rect.x0 - last.rect.x0) < (3 if BULLET.match(last.text) else 1.5) * size or abs(sum(p.rect[::2]) - sum(last.rect[::2])) < 4)
                    and not BULLET.match(p.text)
                    and (len(g) < 2 or abs(step - (last.y - g[-2].y)) < 0.2 * size)):
                best = g
        if best:
            best.append(p)
        else:
            groups.append([p])
    found = []
    for g in groups:
        widths = [p.rect.width for p in g]
        full = len(g) > 3 and statistics.median(widths) > 0.85 * max(widths)  # its own lines show how wide it is
        edge = right or max(p.rect.x1 for p in phrases if p in g or (not full and abs(p.rect.x0 - g[0].rect.x0) < 2))
        breaks = []
        for a, b in zip(g, g[1:]):
            unit = b.units[0]  # a new line was meant if the next word would still have fitted
            word = sum(unit.widths.get(c, 0.5) for c in b.text.split(" ")[0]) * unit.size
            meant = a.rect.x1 + word + 0.3 * unit.size < edge - (0.5 * unit.size if full else 0)
            if not full and not right and a.rect.x1 > edge - 1 and a.rect.width < 25 * a.size:
                meant = not b.text[0].islower()  # a short block, such as an address
            breaks.append(meant and not _is_split(a.text, b.text))
        text = Text([[p] for p in g], breaks)
        middles = [p.rect.x0 + p.rect.x1 for p in g]
        if len(g) > 1 and max(middles) - min(middles) < 4 < max(p.rect.x0 for p in g) - min(p.rect.x0 for p in g):
            text.align = "center"
        found.append(text)
    return found


def _in_order(items):
    """Reading order: columns one after the other, everything else from top to bottom."""
    bands = []
    for item in sorted(items, key=lambda i: i.rect.y0):
        if bands and item.rect.y0 < max(i.rect.y1 for i in bands[-1]) - 2:
            bands[-1].append(item)
        else:
            bands.append([item])
    found = []
    while bands:
        for k in range(len(bands), 0, -1):
            sides = _halves([i for band in bands[:k] for i in band])
            if sides:
                for side in sides:
                    side = _in_order(side)
                    for item in side:
                        item.left = item.left if getattr(item, "left", None) else min(i.rect.x0 for i in side)
                    found += side
                break
        else:
            k, band = 1, sorted(bands[0], key=lambda i: i.rect.x0)
            if len(band) > 1 and all(isinstance(i, Text) and len(i.lines) == 1 for i in band):
                band = [Text([[p for i in band for p in i.lines[0]]])]  # side by side on one line
            found += band
        bands = bands[k:]
    return found


def _halves(items):
    items = sorted(items, key=lambda i: i.rect.x0)
    reach = 0
    for n, item in enumerate(items):
        if n and item.rect.x0 - reach > 8:
            a, b = (pymupdf.Rect(min(i.rect.x0 for i in side), min(i.rect.y0 for i in side),
                                 max(i.rect.x1 for i in side), max(i.rect.y1 for i in side)) for side in (items[:n], items[n:]))
            if min(a.y1, b.y1) - max(a.y0, b.y0) > 40:
                return items[:n], items[n:]
        reach = max(reach, item.rect.x1)
    return None


def _over(unit, boxes):
    middle = (unit.rect.tl + unit.rect.br) / 2
    return any(middle in box for box in boxes)


def _big(page, boxes):
    """Do these pictures fill much of the page? Scanners often store a page in strips."""
    return sum(abs(b & page.rect) for b in boxes) > 0.4 * abs(page.rect)


def _picture_boxes(page):
    return [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]


def _wordless(page, units):
    """Is much of the page a picture that has no words behind it?"""
    hidden = [u for u in units if u.scan]
    return _big(page, [b for b in _picture_boxes(page) if not any(_over(u, [b]) for u in hidden)])


def _sideways(page):
    return any(max(map(abs, line["dir"])) > 0.999 and line["dir"][0] < 0.999 and any(s["text"].strip() for s in line["spans"])
               for block in page.get_text("dict", flags=TEXT_FLAGS)["blocks"] for line in block.get("lines", []))


def _images(page, units):
    """Pictures to keep, and the text without the hidden words that belong to them."""
    boxes, found = _picture_boxes(page), []
    if not boxes:
        return found, units
    hidden = [u for u in units if u.scan]
    read = [b for b in boxes if any(_over(u, [b]) for u in hidden)]
    if _big(page, read):  # a scan: its words are wanted, not a picture of the same words
        skip = read
    else:
        skip, units = [], [u for u in units if not u.scan]
    for info in page.get_image_info(xrefs=True):
        box = pymupdf.Rect(info["bbox"])
        rect = box & page.rect
        if rect.is_empty or min(rect.width, rect.height) < 6 or box in skip:
            continue
        image = Image(rect, *_image_data(page, info, rect))
        image.behind = any(_over(u, [rect]) for u in units)
        found.append(image)
    return found, units


def _image_data(page, info, rect):
    doc, xref, (a, b, c, d, *_) = page.parent, info["xref"], info["transform"]
    with contextlib.suppress(Exception):
        if xref and abs(b) + abs(c) < 0.01 and a > 0 and d > 0 and doc.xref_get_key(xref, "Decode")[0] == "null":
            raw = doc.extract_image(xref)
            if raw["ext"] in ("jpeg", "png") and raw["colorspace"] in (1, 3) and not raw["smask"]:
                return raw["image"], raw["ext"]
            pix = pymupdf.Pixmap(doc, xref)
            if pix.colorspace and raw["colorspace"] in (1, 3):
                if raw["smask"]:
                    pix = pymupdf.Pixmap(pymupdf.Pixmap(pix, 0) if pix.alpha else pix, pymupdf.Pixmap(doc, raw["smask"]))
                return pix.tobytes("png"), "png"
    return page.get_pixmap(dpi=200, clip=rect, alpha=False).tobytes("png"), "png"  # turned or print colours: as it looks


def _fill_under(fills, rect):
    """The colour painted behind rect, as RRGGBB, or None for paper."""
    middle = (rect.tl + rect.br) / 2
    colour = None
    for box, fill in fills:
        if middle in box:
            colour = fill
    return None if colour is None or min(colour) > 0.97 else "".join(f"{round(c * 255):02X}" for c in colour)


def _numbers(pages):
    """Pages 2, 3 and 5."""
    if len(pages) > 6:
        return f"{len(pages)} pages"
    text = [str(n + 1) for n in pages]
    return f"Page{'s' * (len(text) > 1)} " + (", ".join(text[:-1]) + " and " if text[1:] else "") + text[-1]


def _notes(editor, scans, turned, kind):
    notes = []
    if scans:
        notes.append(f"{_numbers(scans)} {'have' if scans[1:] else 'has'} a large picture without readable words. "
                     "If it is a scan, use \"Make scans searchable\" first to get them.")
    if turned:
        notes.append(f"Sideways text on {_numbers(turned).lower()} was left out. Rotate the page first to include it.")
    if editor.copy_protected:
        notes.append(f"The {kind} file has no password.")
    return " ".join(notes)


# ---------- Word ----------

def to_word(editor, path, progress=lambda number: None):
    """Write the document as a .docx file. Returns a note for the user, or ""."""
    _refuse_original(path, editor.sources)
    pages, sizes, scans, turned, words = [], [], [], [], set()
    for n, page in enumerate(editor.doc):
        progress(n)
        units = editor.units(n) + _fields(page)
        scans += [n] * _wordless(page, units)
        turned += [n] * _sideways(page)
        images, units = _images(page, units)
        tables, phrases = _tables(page, units)
        for i in images:
            i.behind = i.behind or any((i.rect.tl + i.rect.br) / 2 in t.rect for t in tables)
        items = _paragraphs(phrases) + tables + [i for i in images if not i.behind]
        behind = [i for i in images if i.behind]
        fills = [(d["rect"], d["fill"]) for d in page.get_drawings() if d["fill"] and d["type"] in ("f", "fs")]
        pages.append((page.rect, behind + _in_order(items), fills))
        words.update(w for u in units for w in re.findall(r"(?<![\w-])\w+(?![\w-])", u.text.lower()))
        sizes += [round(u.size * 2) / 2 for u in units for _ in u.text]
    if not any(items for _, items, _ in pages):
        raise PdfError("There is nothing in this PDF to put in a Word file.")
    writer = _Word(statistics.mode(sizes) if sizes else 11, words)
    for number, (box, items, fills) in enumerate(pages):
        writer.page(box, items, fills, last=number == len(pages) - 1)
    _write_file(path, writer.finish())
    return _notes(editor, scans, turned, "Word")


def _twips(points):
    return round(points * 20)


def _xml(text):
    """Text without the control characters that make Office call a file damaged."""
    return escape(re.sub(r"[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text))


@functools.cache
def _families():
    """{key: font family} for the fonts on this PC."""
    found = {}
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with contextlib.suppress(OSError), winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                for name in re.sub(r"\(.*?\)", "", winreg.EnumValue(key, i)[0]).split("&"):
                    name = re.sub(r"\b(Bold|Italic|Oblique|Regular)\b", "", name).strip()
                    found[_key(name)] = name
    return found


def _family(unit):
    key = re.sub(r"bold|italic|oblique", "", _key(unit.font))
    if key in _families():
        return _families()[key]
    if unit.flags & pymupdf.TEXT_FONT_MONOSPACED or "cour" in key:
        return "Courier New"
    if re.search("sans|helv|arial|gothic", key):  # some of these are wrongly marked as having serifs
        return "Arial"
    if unit.flags & pymupdf.TEXT_FONT_SERIFED or "times" in key or "roman" in key:
        return "Times New Roman"
    return "Arial"


W = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
     'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
     'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
     'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
SMALL = '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="{0}" w:lineRule="exact"/>{1}</w:pPr></w:p>'


class _Word:
    def __init__(self, body, words):
        self.words = words  # that the document uses, in small letters
        self.body = body  # the usual letter size, to tell headings
        self.parts = []
        self.images = []
        self.files = {}
        self.count = 0

    def page(self, box, items, fills, last):
        self.behind = [i.rect for i in items if getattr(i, "behind", False)]
        rects = [i.rect for i in items if not getattr(i, "behind", False)] or [box]
        left = max(18, min(72, min(r.x0 for r in rects) - box.x0))
        right = max(18, min(72, box.x1 - max(r.x1 for r in rects)))
        top = max(18, min(r.y0 for r in rects) - box.y0)
        # Word sets lines a little differently, so leave room at the bottom, or a footer lands on a page of its own.
        bottom = 18
        spare = max(0, 60 - (box.y1 - 18 - max(r.y1 for r in rects)))
        self.left, self.right, self.fills = box.x0 + left, box.x1 - right, fills
        y, table = box.y0 + top, False
        done = y  # how far down the Word page is, as columns are put one below the other
        for item in items:
            if getattr(item, "behind", False):
                self.start = self.left
                self.image(item, 0, box)
                continue
            gap = item.rect.y0 - y if item.rect.y0 > y - 20 else 10  # 10: a new column starts, back at the top
            gap = max(0, min(gap, 10), min(gap, item.rect.y0 - done))
            if gap > 30 and spare:
                cut = min(spare, gap - 20)
                gap, spare = gap - cut, spare - cut
            done += gap + item.rect.height
            self.start = item.left or self.left
            if isinstance(item, Table):
                if gap > 3 or table:
                    self.parts.append(SMALL.format(_twips(max(1, gap)), ""))
                self.table(item)
            elif isinstance(item, Image):
                self.image(item, gap)
            else:
                self.text(item, gap)
            y, table = item.rect.y1, isinstance(item, Table)
        size = (f'<w:sectPr><w:type w:val="nextPage"/><w:pgSz w:w="{_twips(box.width)}" w:h="{_twips(box.height)}"'
                f'{" w:orient=" + quoteattr("landscape") if box.width > box.height else ""}/>'
                f'<w:pgMar w:top="{_twips(top)}" w:right="{_twips(right)}" w:bottom="{_twips(bottom)}" w:left="{_twips(left)}" '
                f'w:header="0" w:footer="0" w:gutter="0"/></w:sectPr>')
        self.parts.append(SMALL.format(20, "") + size if last else SMALL.format(20, size))

    def run(self, unit, text, shade):
        colour = f"{unit.color & 0xFFFFFF:06X}"
        if min(unit.color >> 16 & 255, unit.color >> 8 & 255, unit.color & 255) > 225 and not shade and not _over(unit, self.behind):
            colour = "000000"  # white letters over a picture would vanish on paper
        italic = unit.flags & pymupdf.TEXT_FONT_ITALIC or re.search("italic|oblique", unit.font.lower())
        name = quoteattr(_family(unit))
        look = (f"<w:rFonts w:ascii={name} w:hAnsi={name} w:cs={name}/>" + "<w:b/>" * _bold(unit) + "<w:i/>" * bool(italic)
                + f'<w:color w:val="{colour}"/><w:sz w:val="{max(2, round(unit.size * 2))}"/>')
        return f'<w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{_xml(text)}</w:t></w:r>'

    def end(self, text, following):
        """Text without the hyphen at its end, unless that belongs to the word, as in left-hand."""
        first, last = re.search(r"\S*$", text[:-1])[0].lower(), re.match(r"\w+", following)[0].lower()
        ours = first + last in self.words or not (first in self.words and last in self.words)
        return text[:-1] if ours and first.isalpha() else text

    def text(self, item, gap=0, cell=None, align=None):
        shade = _fill_under(self.fills, item.lines[0][0].rect)
        left, right = (cell.x0, cell.x1) if cell else (self.start, self.right)
        first, rect = item.lines[0][0], item.rect
        align = align or item.align
        middle = (left + right) / 2
        if not cell and not item.left and len(item.lines) == 1 == len(item.lines[0]) and rect.x0 > left + 20:
            if abs((rect.x0 + rect.x1) / 2 - middle) < 4:
                align = "center"
            elif abs(rect.x1 - right) < 2:
                align = "right"
        look = ""
        if not cell and len(item.lines) < 3 and first.size > 1.15 * self.body:
            look += f'<w:pStyle w:val="Heading{1 if first.size > 1.6 * self.body else 2}"/>'
        if shade and not cell:
            look += f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>'
        if len(item.lines[0]) > 1:
            look += "<w:tabs>" + "".join(f'<w:tab w:val="left" w:pos="{max(1, _twips(p.rect.x0 - left - 2 * bool(cell)))}"/>'
                                         for p in item.lines[0][1:]) + "</w:tabs>"
        line = ""
        if len(item.lines) > 1:
            pitch = (item.lines[-1][0].y - first.y) / (len(item.lines) - 1)
            line = f' w:line="{_twips(pitch)}" w:lineRule="exact"'
        look += f'<w:spacing w:before="{_twips(gap)}" w:after="0"{line}/>'
        if cell and len(item.lines[0]) == 1:
            inside = {"left": rect.x0 - left, "right": right - rect.x1}.get(align, 0) - 2
            look += f'<w:ind w:{align}="{_twips(inside)}"/>' if inside > 1 else ""
        elif cell:
            look += f'<w:ind w:left="{max(0, _twips(first.rect.x0 - left - 2))}"/>'
        if align == "left" and not cell:
            start = min(l[0].rect.x0 for l in item.lines[1:]) if item.lines[1:] else first.rect.x0
            look += f'<w:ind w:left="{max(0, _twips(start - left))}" w:firstLine="{max(0, _twips(first.rect.x0 - start))}"/>'
            if first.rect.x0 < start - 1:
                look = look.replace('w:firstLine="0"', f'w:hanging="{_twips(start - first.rect.x0)}"')
        look += f'<w:jc w:val="{align}"/>' * (align != "left")
        runs = []
        for n, line in enumerate(item.lines):
            if n and item.breaks[n - 1]:
                runs.append("<w:r><w:br/></w:r>")
            for k, phrase in enumerate(line):
                if k:
                    runs.append("<w:r><w:tab/></w:r>")
                pieces = phrase.runs
                joined = n + 1 < len(item.lines) and len(line) == 1 and not item.breaks[n]
                for i, (unit, text) in enumerate(pieces):
                    if joined and i == len(pieces) - 1:  # the next line goes on from here
                        following = item.lines[n + 1][0].text
                        text = self.end(text, following) if _is_split(text, following) else text + " "
                    runs.append(self.run(unit, text, shade))
        self.parts.append(f"<w:p><w:pPr>{look}</w:pPr>{''.join(runs)}</w:p>")

    def table(self, item):
        side = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
        lines = "".join(side.format(s) for s in ("top", "left", "bottom", "right", "insideH", "insideV")) if item.ruled else ""
        widths = [b - a for a, b in zip(item.xs, item.xs[1:])]
        self.parts.append(
            f'<w:tbl><w:tblPr><w:tblW w:w="{_twips(sum(widths))}" w:type="dxa"/>'
            f'<w:tblInd w:w="{_twips(item.xs[0] - self.start)}" w:type="dxa"/>'
            f'<w:tblBorders>{lines}</w:tblBorders><w:tblLayout w:type="fixed"/>'
            '<w:tblCellMar><w:left w:w="40" w:type="dxa"/><w:right w:w="40" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{_twips(w)}"/>' for w in widths) + "</w:tblGrid>")
        sides = [None if item.ruled else self.side(item, col) for col in range(len(widths))]
        ends = [[p.rect for c in item.cells if c.col == col and c.cols == 1 for p in c.phrases] for col in range(len(widths))]
        for row in range(len(item.ys) - 1):
            self.parts.append(f'<w:tr><w:trPr><w:cantSplit/><w:trHeight w:val="{_twips(item.ys[row + 1] - item.ys[row])}"/></w:trPr>')
            col = 0
            while col < len(widths):
                cell = next((c for c in item.cells if c.row <= row < c.row + c.rows and c.col <= col < c.col + c.cols), None)
                span = min(cell.cols, len(widths) - col) if cell else 1
                look = f'<w:tcW w:w="{_twips(sum(widths[col:col + span]))}" w:type="dxa"/>'
                look += f'<w:gridSpan w:val="{span}"/>' * (span > 1)
                if cell and cell.rows > 1:
                    look += '<w:vMerge w:val="restart"/>' if row == cell.row else "<w:vMerge/>"
                shade = cell and _fill_under(self.fills, cell.rect)
                look += f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>' if shade else ""
                self.parts.append(f'<w:tc><w:tcPr>{look}<w:vAlign w:val="top"/></w:tcPr>')
                if cell and row == cell.row and cell.phrases:
                    y = cell.rect.y0 + 2
                    for text in _cell_texts(cell):
                        rect, align = text.rect, sides[col]
                        if item.ruled:
                            same = cell.cols == 1 and any(abs(r.x1 - rect.x1) < 1 and abs(r.x0 - rect.x0) > 2 for r in ends[col])
                            align = "right" if same else "left" if len(text.lines[0]) > 1 else self.place(text, cell.rect)
                        self.text(text, max(0, rect.y0 - y) if item.ruled else 0, cell.rect, align)
                        y = rect.y1
                else:
                    self.parts.append(SMALL.format(20, ""))
                self.parts.append("</w:tc>")
                col += span
            self.parts.append("</w:tr>")
        self.parts.append("</w:tbl>")

    @staticmethod
    def place(text, cell):
        """Where in its box does a text stand?"""
        before, after = text.rect.x0 - cell.x0, cell.x1 - text.rect.x1
        if text.align == "center" or (len(text.lines) == 1 and min(before, after) > 6 and abs(before - after) < 4):
            return "center"
        return "right" if len(text.lines) == 1 and before > max(3 * after, after + 4) else "left"

    @staticmethod
    def side(item, col):
        """Which edge do the texts of this column share?"""
        rects = [p.rect for c in item.cells if c.col == col and c.cols == 1 for p in c.phrases]
        if len(rects) < 2:
            return None
        spread = {name: statistics.pstdev(values) for name, values in (
            ("left", [r.x0 for r in rects]), ("right", [r.x1 for r in rects]), ("center", [(r.x0 + r.x1) / 2 for r in rects]))}
        best = min(spread, key=spread.get)
        return best if spread[best] < 0.5 * spread["left"] else "left"

    def image(self, item, gap, page=None):
        """Put a picture in the text, or behind it at its place on the page."""
        self.count += 1
        number = self.files.setdefault(item.data, len(self.files) + 1)  # a background can be on every page
        if number > len(self.images):
            self.images.append((f"image{number}.{item.kind}", item.data))
        wide = item.rect.width if page else min(item.rect.width, self.right - self.left)
        cx, cy = round(wide * 12700), round(item.rect.height * wide / item.rect.width * 12700)
        frame, close = '<wp:inline distT="0" distB="0" distL="0" distR="0">', "</wp:inline>"
        extent, wrap = f'<wp:extent cx="{cx}" cy="{cy}"/>', ""
        if page:
            frame = ('<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="1" behindDoc="1" locked="0" '
                     'layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>' + "".join(
                         f'<wp:position{axis} relativeFrom="page"><wp:posOffset>{round(v * 12700)}</wp:posOffset></wp:position{axis}>'
                         for axis, v in (("H", item.rect.x0 - page.x0), ("V", item.rect.y0 - page.y0))))
            close, wrap = "</wp:anchor>", "<wp:wrapNone/>"
        line = ' w:line="20" w:lineRule="exact"' if page else ""
        self.parts.append(
            f'<w:p><w:pPr><w:spacing w:before="{_twips(gap)}" w:after="0"{line}/>'
            f'<w:ind w:left="{max(0, _twips(min(item.rect.x0, self.right - wide) - self.start))}"/></w:pPr><w:r><w:drawing>'
            f'{frame}{extent}{wrap}<wp:docPr id="{self.count}" name="Picture {self.count}"/><a:graphic>'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr>'
            f'<pic:cNvPr id="{number}" name="Picture {number}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            f'<a:blip r:embed="image{number}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm>'
            f'<a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            "</pic:spPr></pic:pic></a:graphicData></a:graphic>" + close + "</w:drawing></w:r></w:p>")

    def finish(self):
        styles = "".join(
            f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/><w:basedOn w:val="Normal"/>'
            f'<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:outlineLvl w:val="{n - 1}"/></w:pPr></w:style>' for n in (1, 2))
        kind = "application/vnd.openxmlformats-officedocument.wordprocessingml"
        return _package({
            "[Content_Types].xml": _types({"png": "image/png", "jpeg": "image/jpeg"}, {
                "/word/document.xml": f"{kind}.document.main+xml", "/word/styles.xml": f"{kind}.styles+xml"}),
            "_rels/.rels": _relations([("rId1", "officeDocument", "word/document.xml")]),
            "word/_rels/document.xml.rels": _relations(
                [("styles", "styles", "styles.xml")] + [(name.split(".")[0], "image", f"media/{name}") for name, _ in self.images]),
            "word/styles.xml": f'{HEAD}<w:styles {W}><w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
                               f'<w:name w:val="Normal"/><w:qFormat/></w:style>{styles}</w:styles>',
            "word/document.xml": f"{HEAD}<w:document {W}><w:body>{''.join(self.parts)}</w:body></w:document>",
            **{f"word/media/{name}": data for name, data in self.images},
        })


def _cell_texts(cell):
    """The paragraphs in a table cell. Things side by side share a line, with a tab between them."""
    found, alone = [], []
    for row in [*_rows(cell.phrases), None]:
        if row and len(row) == 1:
            alone += row
            continue
        found += sorted(_paragraphs(alone, cell.rect.x1 - max(4, min((p.rect.x0 for p in alone), default=0) - cell.rect.x0)),
                        key=lambda t: t.rect.y0) if alone else []
        found += [Text([row])] if row else []
        alone = []
    return found


def _types(extensions, parts):
    return (f'{HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(f'<Default Extension="{e}" ContentType="{t}"/>' for e, t in extensions.items())
            + "".join(f'<Override PartName="{p}" ContentType="{t}"/>' for p, t in parts.items()) + "</Types>")


def _relations(items):
    return (f'{HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(f'<Relationship Id="{i}" Type="{RELS}/{kind}" Target="{target}"/>' for i, kind, target in items)
            + "</Relationships>")


def _package(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


# ---------- Excel ----------

CODES = "Rs|INR|USD|EUR|GBP|AUD|CAD|CHF|JPY|SGD|AED|NZD"
NUMBER = re.compile(rf"(\()?([-\u2212])?\s?(?:({CODES})\.?|([^\w\s.,()%+-]))?\s?([-\u2212])?\s?(\d[\d.,\u00a0\u202f'\u2019]*?)"
                    rf"\s?(?:(%)|({CODES})|([^\w\s.,()%+-]))?(\))?")


def _value(text):
    """(number as text, Excel format) if the whole text is one clear number or amount, else None."""
    m = NUMBER.fullmatch(text.strip())
    if not m or bool(m[1]) != bool(m[10]):
        return None
    before, after = m[3] or m[4], m[8] or m[9]
    if any(len(s) == 1 and unicodedata.category(s) != "Sc" for s in (before, after) if s):
        return None
    # An ordinary space is not taken as part of a number: 1 250 can be two numbers side by side.
    body = re.sub(r"[\u00a0\u202f'\u2019]", " ", m[6])
    if re.fullmatch(r"\d+", body):
        whole, part, grouped = body, "", False
    elif g := re.fullmatch(r"(\d{1,3}(?:([., ])\d{3})(?:\2\d{3})*|\d{1,2}(?:,\d{2})+,\d{3})(?:([.,])(\d+))?", body):
        if (g[2] or ",") == g[3] or (g[2] == "." and not g[3] and body.count(".") == 1 and body[0] != "0"):
            return None  # 1.250 is 1250 in some countries and 1.25 in others
        whole, part, grouped = re.sub(r"\D", "", g[1]), g[4] or "", True
        if g[2] in (".", ",") and body.count(g[2]) == 1 and not g[3] and body[0] == "0":
            whole, part, grouped = "0", body[2:], False
    elif g := re.fullmatch(r"(\d+)[.,](\d+)", body):
        whole, part, grouped = g[1], g[2], False
    else:
        return None
    if (len(whole) > 1 and whole[0] == "0") or len(whole + part) > 15:
        return None  # a code or an account number, not an amount
    value = f"{whole}.{part}" if part else whole
    look = ("#,##0" if grouped else "0") + ("." + "0" * len(part) if part else "")
    if m[7]:
        value, look = repr(round(float(value) / 100, len(part) + 2)), look + "%"
    look = (f'"{before}"' if before else "") + look + (f' "{after}"' if after else "")
    return ("-" if m[1] or m[2] or m[5] else "") + value, look


def to_excel(editor, path, progress=lambda number: None):
    """Write the tables as an .xlsx file. Returns (how many tables, note)."""
    _refuse_original(path, editor.sources)
    sheets, count, last, scans, turned = [], 0, None, [], []  # sheets are [name, rows, first page, last page]
    for n, page in enumerate(editor.doc):
        progress(n)
        units = editor.units(n) + _fields(page)
        scans += [n] * _wordless(page, units)
        turned += [n] * _sideways(page)
        tables = sorted(_tables(page, units)[0], key=lambda t: (t.rect.y0, t.rect.x0))
        for k, table in enumerate(tables):
            rows = table.grid()
            if k == 0 and last and last[0] == n - 1 and len(last[1].xs) == len(table.xs) and all(
                    abs(a - b) < 12 for a, b in zip(last[1].xs, table.xs)):
                top = last[2][0]  # the table goes on from the page before, perhaps with its headings again
                sheets[-1][1].extend(rows[1:] if rows[0] == top else rows)
                sheets[-1][3] = n
                last = (n, table, last[2])
                continue
            if sheets and sheets[-1][2] == n:
                sheets[-1][1].extend([[], *rows])
            else:
                sheets.append([n, rows, n, n])
            count += 1
            last = (n, table, rows)
    if not sheets:
        raise PdfError("No tables were found, so nothing was saved." + (" " + _notes(editor, scans, turned, "Excel") if scans or turned else ""))
    _write_file(path, _workbook([(f"Page {a + 1}" + (f"-{b + 1}" if b > a else ""), rows) for _, rows, a, b in sheets]))
    return count, _notes(editor, scans, turned, "Excel")


def _letters_for(col):
    name = ""
    while col >= 0:
        name, col = chr(65 + col % 26) + name, col // 26 - 1
    return name


def _workbook(sheets):
    looks, pages = ["General"], []
    for _, rows in sheets:
        body, widths = [], {}
        for r, row in enumerate(rows, 1):
            cells = []
            for c, text in enumerate(row):
                if not text:
                    continue
                place, number = f"{_letters_for(c)}{r}", _value(text)
                if sum(map(bool, row)) > 1:  # a text alone in its row can run on to the right
                    widths[c] = max(widths.get(c, 8), min(60, max(map(len, text.split("\n"))) + 2))
                if number:
                    if number[1] not in looks:
                        looks.append(number[1])
                    cells.append(f'<c r="{place}" s="{looks.index(number[1]) + 1}"><v>{number[0]}</v></c>')
                else:  # stored as plain text, so nothing in it can run as a formula
                    cells.append(f'<c r="{place}" s="{int(chr(10) in text)}" t="inlineStr"><is>'
                                 f'<t xml:space="preserve">{_xml(text[:32767])}</t></is></c>')
            body.append(f'<row r="{r}">{"".join(cells)}</row>')
        cols = "".join(f'<col min="{c + 1}" max="{c + 1}" width="{w}" customWidth="1"/>' for c, w in sorted(widths.items()))
        pages.append(f'{HEAD}<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                     + (f"<cols>{cols}</cols>" if cols else "") + f'<sheetData>{"".join(body)}</sheetData></worksheet>')
    formats = "".join(f'<numFmt numFmtId="{164 + i}" formatCode={quoteattr(look, {chr(34): "&quot;"})}/>' for i, look in enumerate(looks))
    # Style 0 is plain, 1 is text with several lines, the others are the number formats.
    xfs = ('<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
           '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf>'
           + "".join(f'<xf numFmtId="{164 + i}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
                     for i in range(1, len(looks))))
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    names = [f"sheet{i}.xml" for i in range(1, len(sheets) + 1)]
    return _package({
        "[Content_Types].xml": _types({}, {"/xl/workbook.xml": f"{kind}.sheet.main+xml", "/xl/styles.xml": f"{kind}.styles+xml",
                                           **{f"/xl/worksheets/{name}": f"{kind}.worksheet+xml" for name in names}}),
        "_rels/.rels": _relations([("rId1", "officeDocument", "xl/workbook.xml")]),
        "xl/_rels/workbook.xml.rels": _relations(
            [("styles", "styles", "styles.xml")] + [(f"s{i}", "worksheet", f"worksheets/{name}") for i, name in enumerate(names, 1)]),
        "xl/workbook.xml": f'{HEAD}<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{RELS}"><sheets>'
                           + "".join(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="s{i}"/>' for i, (name, _) in enumerate(sheets, 1))
                           + "</sheets></workbook>",
        "xl/styles.xml": f'{HEAD}<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                         f'<numFmts count="{len(looks)}">{formats}</numFmts><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                         '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                         '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                         f'<cellXfs count="{len(looks) + 1}">{xfs}</cellXfs></styleSheet>',
        **{f"xl/worksheets/{name}": page for name, page in zip(names, pages)},
    })
