# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import time

import pymupdf
import pytest

from editor import DRAWINGS, Editor, PdfError
from test_marks import photo, saved, start

RED = (1, 0, 0)


def close(a, b, by=1):
    return all(abs(x - y) <= by for x, y in zip(a, b))


@pytest.mark.parametrize("shape, spot", [("pen", (100, 100)), ("line", (150, 125)), ("arrow", (150, 125)),
                                         ("box", (100, 125)), ("circle", (100, 125))])
def test_drawings(tmp_path, shape, spot):
    ed = start(tmp_path, lambda d, p: None)
    points = [(100, 100), (120, 140), (200, 150)] if shape == "pen" else [(100, 100), (200, 150)]
    ed.add_drawing(0, shape, points, RED)
    page = saved(ed, tmp_path)[0]
    pix = page.get_pixmap()
    assert any(pix.pixel(spot[0] + x, spot[1] + y)[1] < 120 for x in (-1, 0, 1) for y in (-1, 0, 1))
    mark, = ed.marks(0, *DRAWINGS)
    ed.remove_mark(0, mark.xref)
    assert ed.marks(0, *DRAWINGS) == []


def with_pictures(tmp_path):
    def build(doc, page):
        page.insert_image((50, 50, 150, 100), filename=photo(tmp_path / "p.jpg"))
        page.insert_text((60, 200), "words stay")
        again = page.get_images()[0][0]
        page.insert_image((300, 300, 350, 400), xref=again, rotate=90)  # the same picture twice, once turned
    return start(tmp_path, build)


def test_move_and_resize_one_of_two(tmp_path):
    ed = with_pictures(tmp_path)
    turned = next(p for p in ed.pictures(0) if p.rect.x0 > 250)
    look = ed.doc[0].get_pixmap(clip=turned.rect, dpi=72).samples
    assert ed.move_picture(0, turned, turned.rect + (100, 50, 100, 50)) == ""
    out = saved(ed, tmp_path)[0]
    boxes = sorted(tuple(i["bbox"]) for i in out.get_image_info())
    assert close(boxes[0], (50, 50, 150, 100)) and close(boxes[1], (400, 350, 450, 450))
    now = out.get_pixmap(clip=(400, 350, 450, 450), dpi=72).samples
    assert sum(abs(a - b) > 40 for a, b in zip(look, now)) < 0.03 * len(look)  # still turned the same way
    assert "words stay" in out.get_text()
    first = next(p for p in ed.pictures(0) if p.rect.x0 < 100)
    ed.move_picture(0, first, pymupdf.Rect(50, 50, 250, 150))
    assert any(close(p.rect, (50, 50, 250, 150)) for p in ed.pictures(0)) and len(ed.pictures(0)) == 2
    ed.undo(), ed.undo()
    assert sorted(round(p.rect.x0) for p in ed.pictures(0)) == [50, 300]


def test_replace_and_delete_leave_nothing_behind(tmp_path):
    ed = start(tmp_path, lambda d, p: p.insert_image((50, 50, 150, 100), filename=photo(tmp_path / "p.jpg")))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 40), False)
    pix.clear_with(120)
    pix.save(tmp_path / "new.png")
    ed.replace_picture(0, ed.pictures(0)[0], tmp_path / "new.png")
    out = saved(ed, tmp_path)
    left = [x for x in range(1, out.xref_length()) if out.xref_get_key(x, "Subtype")[1] == "/Image"]
    assert len(left) == 1 and out.xref_get_key(left[0], "Width")[1] == "80"
    assert out[0].get_pixmap().pixel(100, 75) == (120, 120, 120)
    ed.delete_picture(0, ed.pictures(0)[0])
    ed.save(tmp_path / "none.pdf")
    out = pymupdf.open(tmp_path / "none.pdf")
    assert not any(out.xref_get_key(x, "Subtype")[1] == "/Image" for x in range(1, out.xref_length()))


def test_cropped_picture_gives_a_warning(tmp_path):
    def build(doc, page):
        page.insert_image((50, 50, 250, 150), filename=photo(tmp_path / "p.jpg"))
        x = page.get_contents()[-1]
        doc.update_stream(x, b"q 50 742 60 50 re W n " + doc.xref_stream(x) + b" Q")
    ed = start(tmp_path, build)
    picture, = ed.pictures(0)
    assert "cropped" in ed.move_picture(0, picture, picture.rect + (100, 100, 100, 100))
    assert close(ed.pictures(0)[0].rect, (150, 150, 350, 250))


def test_pages_sharing_one_stream_stay_apart(tmp_path):
    def build(doc, page):
        page.insert_image((50, 50, 150, 100), filename=photo(tmp_path / "p.jpg"))
        other = doc.new_page()
        for key in ("Contents", "Resources"):
            doc.xref_set_key(other.xref, key, doc.xref_get_key(doc[0].xref, key)[1])
    ed = start(tmp_path, build)
    ed.move_picture(0, ed.pictures(0)[0], pymupdf.Rect(200, 200, 300, 250))
    assert close(ed.pictures(0)[0].rect, (200, 200, 300, 250)) and close(ed.pictures(1)[0].rect, (50, 50, 150, 100))
    ed.delete_picture(0, ed.pictures(0)[0])
    assert ed.pictures(0) == [] and len(ed.pictures(1)) == 1


def test_scan_of_a_page_is_not_a_picture_to_move(tmp_path):
    from test_editor import scan_pdf
    scan_pdf(tmp_path / "s.pdf", hidden=False)
    assert Editor(tmp_path / "s.pdf").pictures(0) == []


def test_watermark(tmp_path):
    def build(doc, page):
        page.insert_text((72, 100), "Hello")
        doc.new_page(width=842, height=595)
    ed = start(tmp_path, build)
    ed.watermark("DRAFT \u20b9", (0.5, 0.5, 0.5))
    out = saved(ed, tmp_path)
    for page in out:
        words = page.get_text("rawdict")["blocks"]
        line = next(l for b in words for l in b["lines"] if abs(l["dir"][0]) < 0.99)
        assert line["dir"][1] < 0  # climbs to the right
        assert all(pymupdf.Rect(c["bbox"]) in page.rect for s in line["spans"] for c in s["chars"])
        middle = [(c["bbox"][0] + c["bbox"][2]) / 2 for s in line["spans"] for c in s["chars"]]
        assert abs((middle[0] + middle[-1]) / 2 - page.rect.width / 2) < 40
    assert any(u.text == "Hello" for u in ed.units(0)) and not any("DRAFT" in u.text for u in ed.units(0))
    with pytest.raises(PdfError):
        ed.watermark("  ", RED)


@pytest.mark.parametrize("unclosed", [b"q ", b""])
@pytest.mark.parametrize("tool", ["watermark", "add text", "edit", "rewrite", "search"])
def test_text_lands_right_on_a_page_that_leaves_its_scale_changed(tmp_path, tool, unclosed):
    def build(doc, page):
        if tool == "search":
            picture = pymupdf.open()
            picture.new_page().insert_text((72, 100), "Hello there", fontsize=20)
            page.insert_image(page.rect, pixmap=picture[0].get_pixmap(dpi=150))
        else:
            page.insert_text((72, 100), "Hello there", fontsize=20)
        page.clean_contents()
        own = page.get_contents()[0]
        flip, back = b".24 0 0 -.24 0 842 cm ", b"4.1666667 0 0 -4.1666667 0 3508.3333 cm "
        doc.update_stream(own, unclosed + flip + b"q " + back + doc.xref_stream(own) + b" Q")
    ed = start(tmp_path, build)
    if tool == "watermark":
        ed.watermark("DRAFT", RED)
    elif tool == "add text":
        ed.add_text(0, pymupdf.Point(72, 300), "Added")
    elif tool == "edit":
        ed.replace(0, [(ed.units(0)[0], "Goodbye")])
    elif tool == "rewrite":
        ed.rewrite(0, ed.paragraphs(0)[0], "Rewritten")
    else:
        assert ed.make_searchable() == (1, 0)
    page = saved(ed, tmp_path)[0]
    if tool == "watermark":
        line = next(l for b in page.get_text("dict")["blocks"] for l in b["lines"] if abs(l["dir"][0]) < 0.99)
        box = pymupdf.Rect(line["bbox"])
        assert line["dir"][1] < 0 and box.width > 400
        assert close((box.tl + box.br) / 2, (page.rect.width / 2, page.rect.height / 2), 25)
    else:
        word = {"add text": "Added", "edit": "Goodbye", "rewrite": "Rewritten", "search": "Hello"}[tool]
        box, = page.search_for(word)
        assert abs(box.x0 - 72) < (10 if tool == "search" else 4) and abs((box.y0 + box.y1) / 2 - (300 if tool == "add text" else 94)) < 8


def test_watermark_on_many_pages_stays_small(tmp_path):
    def build(doc, page):
        for _ in range(99):
            doc.new_page()
    ed = start(tmp_path, build)
    ed.watermark("CONFIDENTIAL", (0.5, 0.5, 0.5))
    ed.number_pages("Page {n} of {all}", "bottom center")
    ed.save(tmp_path / "o.pdf")
    assert (tmp_path / "o.pdf").stat().st_size < 1_500_000


def test_page_numbers(tmp_path):
    def build(doc, page):
        doc.new_page().insert_text((500, 818), "here already")
        doc.new_page().set_rotation(90)
    ed = start(tmp_path, build)
    note = ed.number_pages("Page {n} of {all}", "bottom right", start=3)
    out = saved(ed, tmp_path)
    for i, page in enumerate(out):
        at = page.search_for(f"Page {i + 3} of 5")[0]
        assert abs(at.x1 - (page.rect.width - 36)) < 2 and at.y0 > page.rect.height - 45
    assert "page 2" in note and "1" not in note.replace("page 2", "")


# ----- the other tools on a page with a watermark -----

def watermarked(tmp_path, ours):
    def build(doc, page):
        for i in range(45):
            page.insert_text((50, 60 + 16 * i), f"row{i:02d} plain words that must stay readable on this page", fontsize=9)
    ed = start(tmp_path, build)
    if ours:
        ed.watermark("DRAFT", (0.5, 0.5, 0.5))
    else:  # as another program would store it: letters among the page's own
        page = ed.doc[0]
        writer = pymupdf.TextWriter(page.rect)
        writer.append((60, 480), "DRAFT", fontsize=180)
        writer.write_text(page, opacity=0.25, morph=(pymupdf.Point(297, 421), pymupdf.Matrix(55)))
    ed.save(tmp_path / "w.pdf")
    return Editor(tmp_path / "w.pdf")


def same_outside(was, now, box, by=8):
    """Do two pictures of a page (72 dpi) match everywhere but in box and by dots around it?"""
    a, b, wide = was.samples, now.samples, was.stride
    x0, x1 = int(box.x0 - by) * was.n, int(box.x1 + by) * was.n
    for y in range(was.height):
        rows = a[y * wide:(y + 1) * wide], b[y * wide:(y + 1) * wide]
        if box.y0 - by <= y <= box.y1 + by:
            rows = [r[:x0] + r[x1:] for r in rows]
        if rows[0] != rows[1]:
            return False
    return True


@pytest.mark.parametrize("ours", [True, False])
def test_black_out_under_a_watermark(tmp_path, ours):
    ed = watermarked(tmp_path, ours)
    was = ed.doc[0].get_pixmap()
    box = pymupdf.Rect(150, 330, 350, 410)
    ed.black_out(0, box)
    now = ed.doc[0].get_pixmap()
    dots = now.samples
    black = sum(dots[i:i + 3] == b"\0\0\0" for i in range(0, len(dots), 3))
    assert black < 1.15 * abs(box)
    words = [w for w in ed.doc[0].get_text("words") if w[4] not in ("DRAFT",)]
    assert not any(pymupdf.Rect(w[:4]).tl + (3, 4) in box for w in words)
    if ours:
        assert same_outside(was, now, box) and "DRAFT" in ed.doc[0].get_text()
        ed.save(tmp_path / "o.pdf")
        assert "DRAFT" in pymupdf.open(tmp_path / "o.pdf")[0].get_text()


def test_black_out_a_whole_watermark_removes_it(tmp_path):
    ed = watermarked(tmp_path, True)
    began = time.time()
    ed.black_out(0, ed.doc[0].rect)
    assert time.time() - began < 5  # a full page of text once took 40 seconds
    ed.save(tmp_path / "o.pdf")
    assert pymupdf.open(tmp_path / "o.pdf")[0].get_text().strip() == ""


def test_edit_under_a_watermark(tmp_path):
    ed = watermarked(tmp_path, True)
    was = ed.doc[0].get_pixmap()
    unit = next(u for u in ed.units(0) if "row22" in u.text)
    ed.replace(0, [(unit, unit.text.replace("plain", "other"))])
    text = ed.doc[0].get_text()
    assert "row22 other words" in text and "DRAFT" in text
    assert same_outside(was, ed.doc[0].get_pixmap(), unit.rect + (-3, -3, 30, 3))


@pytest.mark.parametrize("ours", [True, False])
def test_highlight_under_a_watermark(tmp_path, ours):
    ed = watermarked(tmp_path, ours)
    word = ed.doc[0].search_for("readable")[22]
    y = (word.y0 + word.y1) / 2
    box, = ed.selection(0, pymupdf.Point(word.x0 + 1, y), pymupdf.Point(word.x1 - 1, y))
    assert close(box, word, 3)


def test_page_numbers_do_not_blame_the_watermark(tmp_path):
    assert watermarked(tmp_path, True).number_pages("{n}", "bottom centre") == ""


def test_replacing_keeps_text_on_top(tmp_path):
    def build(doc, page):
        page.insert_image((50, 50, 250, 150), filename=photo(tmp_path / "p.jpg"))
        page.draw_rect((100, 80, 200, 120), color=None, fill=(0, 1, 0))
    ed = start(tmp_path, build)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 40), False)
    pix.set_rect(pix.irect, (120, 120, 120))
    pix.set_rect(pymupdf.IRect(0, 0, 80, 10), (200, 100, 0))
    pix.save(tmp_path / "new.png")
    ed.replace_picture(0, ed.pictures(0)[0], tmp_path / "new.png")
    look = ed.doc[0].get_pixmap()
    assert look.pixel(150, 100) == (0, 255, 0) and look.pixel(70, 140) == (120, 120, 120) and look.pixel(70, 60) == (200, 100, 0)
    assert close(ed.pictures(0)[0].rect, (50, 50, 250, 150))


def test_move_on_a_cropped_page(tmp_path):
    def build(doc, page):
        page.insert_image((150, 150, 250, 200), filename=photo(tmp_path / "p.jpg"))
        page.set_cropbox((40, 60, 500, 700))
    ed = start(tmp_path, build)
    picture, = ed.pictures(0)
    assert close(picture.rect, (110, 90, 210, 140))
    assert ed.move_picture(0, picture, picture.rect + (50, 70, 50, 70)) == ""
    assert close(ed.pictures(0)[0].rect, (160, 160, 260, 210))
    look = ed.doc[0].get_pixmap()
    assert look.pixel(180, 185)[0] > 200 and look.pixel(240, 185)[2] > 200
