# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import pymupdf
import pytest

from editor import Editor, PdfError
from test_pages import everything

NOTE, HIGHLIGHT = pymupdf.PDF_ANNOT_TEXT, pymupdf.PDF_ANNOT_HIGHLIGHT
BOX = pymupdf.Rect(60, 88, 300, 106)


def saved(ed, tmp_path):
    ed.save(tmp_path / "out.pdf")
    return pymupdf.open(tmp_path / "out.pdf")


def holds(doc, word):
    data = everything(doc)
    forms = [word.encode(), word.encode("utf-16-be"), word.encode().hex().encode()]
    return any(f.lower() in data.lower() for f in forms)


def start(tmp_path, build):
    doc = pymupdf.open()
    build(doc, doc.new_page())
    doc.save(tmp_path / "in.pdf")
    return Editor(tmp_path / "in.pdf")


def test_comments(tmp_path):
    ed = start(tmp_path, lambda d, p: p.insert_text((72, 100), "Hello"))
    ed.add_comment(0, pymupdf.Point(100, 100), "First\nsecond line \u20b9")
    ed.set_comment(0, ed.marks(0, NOTE)[0].xref, "Changed")
    out = saved(ed, tmp_path)
    page = out[0]
    note = page.first_annot
    assert note.info["content"] == "Changed" and note.info["title"] == ""
    ed.set_comment(0, ed.marks(0, NOTE)[0].xref, " ")
    assert ed.marks(0, NOTE) == []
    ed.undo()
    assert ed.marks(0, NOTE)[0].text == "Changed"


def test_highlight(tmp_path):
    def build(doc, page):
        for i in range(3):
            page.insert_text((72, 100 + 15 * i), f"line {i} some words here")
    ed = start(tmp_path, build)
    a, b = pymupdf.Point(100, 97), pymupdf.Point(110, 127)
    for ends in ((a, b), (b, a)):  # dragged down or up
        assert len(ed.selection(0, *ends)) == 3
        ed.highlight(0, *ends)
        mark, = ed.marks(0, HIGHLIGHT)
        ed.remove_highlight(0, mark.xref)
        assert ed.marks(0, HIGHLIGHT) == []
    with pytest.raises(PdfError, match="no text"):
        ed.highlight(0, pymupdf.Point(300, 500), pymupdf.Point(400, 520))


def test_highlight_chooses_whole_words(tmp_path):
    def build(doc, page):
        for x, y, text in [(72, 100, "Item one"), (400, 100, "1,250.00"), (72, 130, "Next row"), (400, 130, "99.00")]:
            page.insert_text((x, y), text)
    ed = start(tmp_path, build)

    def words(x0, y0, x1, y1):
        boxes = ed.selection(0, pymupdf.Point(x0, y0), pymupdf.Point(x1, y1))
        return [ed.doc[0].get_textbox(b + (0, 3, 0, -3)).strip() for b in boxes]
    assert words(74, 97, 80, 97) == ["Item"]  # a level drag
    assert words(120, 98, 74, 96) == ["Item one"]
    assert words(405, 97, 430, 98) == ["1,250.00"]
    assert words(74, 97, 430, 97) == ["Item one", "1,250.00"]
    assert words(200, 300, 300, 320) == []


def photo(path, orientation=None):
    """Red on the left, blue on the right; orientation says how a camera was held."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
    pix.set_rect(pymupdf.IRect(0, 0, 100, 100), (255, 0, 0))
    pix.set_rect(pymupdf.IRect(100, 0, 200, 100), (0, 0, 255))
    data = pix.tobytes("jpeg")
    if orientation:
        exif = b"Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0" + bytes([orientation]) + b"\0\0\0\0\0\0GPSPLACE"
        data = data[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + data[2:]
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("orientation, first, last, tall", [
    (None, "red", "blue", False), (3, "blue", "red", False), (6, "red", "blue", True), (8, "blue", "red", True)])
def test_picture_is_upright_and_forgets_where_it_was_taken(tmp_path, orientation, first, last, tall):
    ed = start(tmp_path, lambda d, p: None)
    ed.add_picture(0, photo(tmp_path / "p.jpg", orientation), pymupdf.Rect(100, 100, 100, 100))
    out = saved(ed, tmp_path)
    box = pymupdf.Rect(out[0].get_image_info()[0]["bbox"])
    assert abs(box.width - 150) < 1 and abs(box.height - (300 if tall else 75)) < 1 and abs(box.x0 - 100) < 1
    pix = out[0].get_pixmap()
    ends = [(105, 105), (105, 390)] if tall else [(105, 130), (240, 130)]
    seen = ["red" if pix.pixel(*e)[0] > 200 else "blue" for e in ends]
    assert seen == [first, last] and b"GPSPLACE" not in everything(out)


def test_picture_near_edge_see_through_and_bad_file(tmp_path):
    ed = start(tmp_path, lambda d, p: p.draw_rect(p.rect, fill=(0, 1, 0)))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), True)
    pix.clear_with()
    pix.save(tmp_path / "clear.png")
    ed.add_picture(0, tmp_path / "clear.png", pymupdf.Rect(590, 835, 590, 835))
    page = ed.doc[0]
    assert pymupdf.Rect(page.get_image_info()[0]["bbox"]) in page.rect + (-1, -1, 1, 1)
    assert page.get_pixmap().pixel(500, 750) == (0, 255, 0)
    (tmp_path / "bad.png").write_bytes(b"nope")
    with pytest.raises(PdfError, match="picture"):
        ed.add_picture(0, tmp_path / "bad.png", BOX)


# ----- blacking out: nothing under the box may stay in the file -----

def test_black_out_text_keeps_neighbours(tmp_path):
    def build(doc, page):
        for i, text in enumerate(["ABOVEgyj line", "Name: QZSECRET end", "BELOW line"]):
            page.insert_text((72, 88 + 12 * i), text, fontsize=11)
        page.draw_line((50, 80), (50, 130))
    ed = start(tmp_path, build)
    word, ed_end = ed.doc[0].search_for("QZSECRET")[0], ed.doc[0].search_for("end")[0].x0
    assert ed.black_out(0, pymupdf.Rect(word.x0, 93, word.x1, 102)) == ""
    out = saved(ed, tmp_path)
    text = out[0].get_text()
    assert not holds(out, "QZSECRET") and "ABOVEgyj line" in text and "BELOW line" in text and "Name:" in text and "end" in text
    assert abs(out[0].search_for("end")[0].x0 - ed_end) < 0.2  # the rest of the line has not moved
    assert out[0].get_pixmap().pixel(int(word.x0 + 5), 97) == (0, 0, 0)
    ed.undo()
    assert "QZSECRET" in ed.doc[0].get_text()


def test_black_out_removes_every_hidden_copy(tmp_path):
    def build(doc, page):
        page.insert_text((72, 100), "XYZ")
        x = page.get_contents()[-1]
        doc.update_stream(x, b"/Span <</ActualText (QA\\(1\\)SECRET)>> BDC\n" + doc.xref_stream(x) + b"\nEMC")
        page.insert_text((72, 100), "QGSECRET", render_mode=3)
        page.insert_text((72, 100), "QLSECRET", oc=doc.add_ocg("off", on=False))
        w = pymupdf.Widget()
        w.rect, w.field_type, w.field_name, w.field_value = pymupdf.Rect(72, 90, 200, 105), 7, "n", "QWSECRET"
        page.add_widget(w)
        page.add_text_annot((80, 88), "QNSECRET")
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 90, 150, 105), "uri": "http://QUSECRET.x"})
        tree, mark, alone = (doc.get_new_xref() for _ in range(3))
        doc.update_object(mark, f"<</S/P/P {tree} 0 R/Pg {page.xref} 0 R/ActualText(QTSECRET)/Alt<{b'QHSECRET'.hex()}>/T(QVSECRET)>>")
        doc.update_object(alone, f"<</S/P/P {tree} 0 R/Alt(QXSECRET)>>")
        doc.update_object(tree, f"<</Type/StructTreeRoot/K[{mark} 0 R {alone} 0 R]>>")
        doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{tree} 0 R")
        xfa = doc.get_new_xref()
        doc.update_object(xfa, "<<>>")
        doc.update_stream(xfa, b"<n>QFSECRET</n>")
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm/XFA", f"{xfa} 0 R")
    ed = start(tmp_path, build)
    hidden = ["SECRET"] + [f"Q{c}SECRET" for c in "GLWNUTHVXF"]
    assert all(holds(ed.doc, h) for h in hidden)
    ed.black_out(0, BOX)
    out = saved(ed, tmp_path)
    assert [h for h in hidden if holds(out, h)] == []


def solid(kind, tmp_path):
    pix = pymupdf.Pixmap(pymupdf.csGRAY if kind == "gray" else pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 200), False)
    pix.clear_with(77)
    return pix.tobytes("jpeg" if kind == "jpeg" else "png")


@pytest.mark.parametrize("kind", ["rgb", "gray", "jpeg", "mask"])
def test_black_out_picture_pixels(tmp_path, kind):
    def build(doc, page):
        mask = None
        if kind == "mask":  # the shape of a see-through signature lives in its mask
            m = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 400, 200), False)
            m.clear_with(90)
            mask = m.tobytes("png")
        page.insert_image((60, 100, 260, 200), stream=solid(kind, tmp_path), mask=mask)
    ed = start(tmp_path, build)
    ed.black_out(0, pymupdf.Rect(60, 100, 260, 150))
    out = saved(ed, tmp_path)
    pictures = [pymupdf.Pixmap(out, x) for x in range(1, out.xref_length()) if out.xref_get_key(x, "Subtype")[1] == "/Image"]
    assert pictures
    for pix in pictures:
        old = 90 if kind == "mask" and pix.n == 1 else 77
        assert abs(pix.pixel(200, 40)[0] - old) > 10, "still there under the box"
    assert any(abs(p.pixel(200, 160)[0] - 77) < 4 for p in pictures)  # the rest of the picture stays


def test_black_out_picture_listed_on_another_page(tmp_path):
    def build(doc, page):
        page.insert_image((60, 80, 260, 180), stream=solid("rgb", tmp_path))
        other = doc.new_page()
        doc.xref_set_key(other.xref, "Resources", doc.xref_get_key(doc[0].xref, "Resources")[1])
    ed = start(tmp_path, build)
    ed.black_out(0, pymupdf.Rect(50, 70, 270, 190))
    out = saved(ed, tmp_path)
    for x in range(1, out.xref_length()):
        if out.xref_get_key(x, "Subtype")[1] == "/Image":
            assert 77 not in set(pymupdf.Pixmap(out, x).samples)


def test_black_out_drawings(tmp_path):
    def build(doc, page):
        page.draw_circle((100, 97), 5)
        page.draw_line((40, 97), (400, 97))  # a table line
    ed = start(tmp_path, build)
    assert ed.black_out(0, BOX) == ""
    assert not any(i[0] == "c" for d in ed.doc[0].get_drawings() for i in d["items"])
    ed.undo()
    assert "drawing" in ed.black_out(0, pymupdf.Rect(60, 88, 100, 106))


def test_black_out_says_where_the_words_remain(tmp_path):
    def build(doc, page):
        page.insert_text((72, 100), "Maya Collins")
        doc.new_page().insert_text((72, 100), "For Maya Collins only")
        doc.set_metadata({"title": "Letter to Maya Collins"})
        doc.set_toc([[1, "Maya Collins", 1]])
    ed = start(tmp_path, build)
    warning = ed.black_out(0, BOX)
    assert "page 2" in warning and "bookmarks" in warning and "title" in warning
    assert "collins, maya" in warning and "attached" not in warning


def test_black_out_looks_for_single_words_and_attachments(tmp_path):
    def build(doc, page):
        page.insert_text((72, 100), "Customer: Maya Collins")
        doc.new_page().insert_text((72, 100), "MAYA COLLINS, by hand")
        doc.embfile_add("data.xml", b"<n>Maya</n>")
    warning = start(tmp_path, build).black_out(0, BOX)
    assert "page 2: collins, maya" in warning and "attached" in warning


def test_black_out_codes(tmp_path):
    def build(doc, page):
        shape = page.new_shape()  # a QR code drawn as one path
        for i in range(20):
            shape.draw_rect((70 + 8 * (i % 5), 200 + 8 * (i // 5), 74 + 8 * (i % 5), 204 + 8 * (i // 5)))
        shape.finish(fill=(0, 0, 0), color=None)
        shape.commit()
        for i in range(12):  # a barcode of separate strokes
            page.draw_line((80 + 4 * i, 92), (80 + 4 * i, 102), width=1 + i % 3)
    ed = start(tmp_path, build)
    assert ed.black_out(0, BOX) == ""
    assert not any(i[0] == "l" for d in ed.doc[0].get_drawings() for i in d["items"])
    ed.black_out(0, pymupdf.Rect(60, 190, 90, 260))
    squares = [i[1] for d in ed.doc[0].get_drawings() for i in d["items"] if i[0] == "re" and i[1].width < 5]
    assert len(squares) == 8 and all(r.x0 >= 90 for r in squares)  # only those outside the box are left


def test_black_out_leaves_the_rest_of_the_page_alone(tmp_path):
    def build(doc, page):
        page.draw_rect(page.rect, color=None, fill=(0.9, 0.95, 1))
        page.draw_circle((200, 200), 8, width=2)
        page.insert_text((185, 188), "above it", fontsize=9)
        page.insert_text((214, 203), "beside it", fontsize=9)
        page.draw_line((150, 215), (300, 215))
        page.insert_text((150, 230), "below: 1,250.00 and more", fontsize=9)
    ed = start(tmp_path, build)
    was = ed.doc[0].get_pixmap(dpi=144)
    ed.black_out(0, pymupdf.Rect(189, 189.5, 211, 211))
    now = ed.doc[0].get_pixmap(dpi=144)
    for y in range(now.height):
        for x in range(now.width):
            if not (376 <= x <= 424 and 376 <= y <= 424):
                assert was.pixel(x, y) == now.pixel(x, y), (x, y)


@pytest.mark.parametrize("kind", ["one bit", "stencil", "indexed"])
def test_black_out_scanner_pictures(tmp_path, kind):
    """Rows of a striped picture. After blacking out the top half no stripes may be left there."""
    row = b"\xaa" * 25 if kind != "indexed" else bytes([0, 1]) * 100
    def build(doc, page):
        page.insert_image((60, 100, 260, 200), stream=solid("gray", tmp_path))
        x = page.get_images()[0][0]
        settings = {"one bit": "/ColorSpace/DeviceGray/BitsPerComponent 1", "stencil": "/ImageMask true/BitsPerComponent 1",
                    "indexed": "/ColorSpace[/Indexed/DeviceRGB 1<ff000000ff00>]/BitsPerComponent 8"}[kind]
        doc.update_object(x, f"<</Type/XObject/Subtype/Image/Width 200/Height 100{settings}>>")
        doc.update_stream(x, row * 100)
    ed = start(tmp_path, build)
    assert len(set(ed.doc[0].get_pixmap(clip=(100, 110, 140, 140), dpi=144).samples)) > 1
    ed.black_out(0, pymupdf.Rect(60, 100, 260, 150))
    out = saved(ed, tmp_path)
    found = [x for x in range(1, out.xref_length()) if out.xref_get_key(x, "Subtype")[1] == "/Image"]
    assert found
    for x in found:
        pix = pymupdf.Pixmap(out, x)
        assert len({pix.pixel(i, 20) for i in range(20, 180)}) == 1, "still there under the box"
        assert len({pix.pixel(i, 80) for i in range(20, 180)}) > 1


def test_black_out_scan_forgets_read_text(tmp_path):
    from test_editor import scan_pdf
    scan_pdf(tmp_path / "s.pdf", hidden=True)
    ed = Editor(tmp_path / "s.pdf")
    ed.read_scan(0)
    ed.black_out(0, pymupdf.Rect(195, 100, 300, 130))
    assert not any("Jonathan" in u.text for u in ed.units(0)) and any("Customer" in u.text for u in ed.units(0))
    ed.save(tmp_path / "o.pdf")
    again = Editor(tmp_path / "o.pdf")
    again.read_scan(0)
    assert not any("Jon" in u.text for u in again.units(0))


def test_black_out_nothing(tmp_path):
    ed = start(tmp_path, lambda d, p: None)
    with pytest.raises(PdfError):
        ed.black_out(0, pymupdf.Rect(10, 10, 10, 10))
    assert not ed.dirty
