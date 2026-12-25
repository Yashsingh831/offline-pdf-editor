# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import pymupdf
import pytest

from editor import Editor, PdfError


def find(ed, text, page=0):
    return next(u for u in ed.units(page) if text in u.text)


def all_streams(path):
    doc = pymupdf.open(path)
    return b"".join(doc.xref_stream(x) or b"" for x in range(1, doc.xref_length()) if doc.xref_is_stream(x))


@pytest.fixture
def invoice(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 80), "INVOICE", fontsize=20, fontname="hebo")
    page.insert_text((72, 120), "John Smith", fontsize=11, color=(0, 0, 1))
    page.insert_text((72, 132), "gypsy lane", fontsize=11)
    font = pymupdf.Font("helv")
    for y, label, amount in [(200, "Design work", "1,250.00"), (230, "Total", "1,250.00")]:
        page.insert_text((72, y), label, fontsize=11)
        page.insert_text((500 - font.text_length(amount, 11), y), amount, fontsize=11)
    page.draw_line((72, 215), (500, 215))
    path = tmp_path / "invoice.pdf"
    doc.save(path)
    return path


def test_name_and_price(invoice, tmp_path):
    original = invoice.read_bytes()
    ed = Editor(invoice)
    ed.replace(0, [(find(ed, "John"), "Priya Rao")])
    price = find(ed, "1,250.00")
    ed.replace(0, [(price, "11,480.00")])
    out = tmp_path / "out.pdf"
    ed.save(out)

    again = Editor(out)
    text = again.doc[0].get_text()
    assert "Priya Rao" in text and "11,480.00" in text and "John" not in text
    assert "gypsy lane" in text and "INVOICE" in text
    assert text.count("1,250.00") == 1  # the total is a separate piece of text
    assert b"John" not in all_streams(out) and b"4a6f686e" not in all_streams(out).lower()
    assert len(again.doc[0].get_drawings()) == 1
    new = find(again, "11,480.00")
    assert abs(new.rect.x1 - price.rect.x1) < 0.5
    assert abs(new.origin.y - price.origin.y) < 0.1
    assert find(again, "Priya").color == 0x0000FF
    assert invoice.read_bytes() == original


def test_undo_delete_and_dirty(invoice):
    ed = Editor(invoice)
    assert not ed.dirty and not ed.undo()
    ed.replace(0, [(find(ed, "John"), "")])
    assert ed.dirty and "John" not in ed.doc[0].get_text()
    assert ed.undo()
    assert "John Smith" in ed.doc[0].get_text() and not ed.dirty


def test_never_overwrites_original(invoice):
    ed = Editor(invoice)
    with pytest.raises(PdfError, match="original"):
        ed.save(str(invoice).upper())


def test_bad_files(invoice, tmp_path):
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf")
    with pytest.raises(PdfError):
        Editor(junk)
    with pytest.raises(PdfError):
        Editor(tmp_path / "missing.pdf")
    locked = tmp_path / "locked.pdf"
    pymupdf.open(invoice).save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    with pytest.raises(PdfError, match="password"):
        Editor(locked)
    ed = Editor(invoice)
    with pytest.raises(PdfError):
        ed.save(tmp_path / "no such folder" / "x.pdf")


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_rotated_page(tmp_path, angle):
    doc = pymupdf.open()
    page = doc.new_page()
    page.set_rotation(angle)
    # Text that reads upright once the viewer applies the rotation.
    point = pymupdf.Point(100, 100) * page.derotation_matrix
    page.insert_text(point, "Name here", rotate=angle)
    path = tmp_path / "r.pdf"
    doc.save(path)
    ed = Editor(path)
    unit = find(ed, "Name here")
    assert abs(unit.origin.x - 100) < 1 and abs(unit.origin.y - 100) < 1
    ed.replace(0, [(unit, "Other")])
    assert abs(find(ed, "Other").origin.x - 100) < 1


def test_missing_characters_use_another_font(invoice):
    ed = Editor(invoice)
    for sign in "₹€":
        note = ed.replace(0, [(find(ed, "1,250.00"), sign + "99.00")])
        unit = find(ed, sign + "99.00")
        assert unit.rect.width > 20
        if sign == "₹":
            assert "font" in note
        ed.undo()


def test_unsupported_script_is_refused(invoice):
    ed = Editor(invoice)
    with pytest.raises(PdfError):
        ed.replace(0, [(find(ed, "John"), "नमस्ते")])
    assert "John Smith" in ed.doc[0].get_text() and not ed.dirty


def test_long_text_shrinks_then_refuses(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Name")
    page.insert_text((160, 100), "Column two")
    path = tmp_path / "c.pdf"
    doc.save(path)
    ed = Editor(path)
    note = ed.replace(0, [(find(ed, "Name"), "A longer name here!!")])
    assert "smaller" in note
    assert find(ed, "A longer").rect.x1 <= 160
    with pytest.raises(PdfError, match="too long"):
        ed.replace(0, [(find(ed, "A longer"), "far too long " * 8)])
    assert "A longer name" in ed.doc[0].get_text()


def test_tight_lines_keep_neighbours(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for i, word in enumerate(["Aygj top", "Mygj middle", "Aygj last"]):
        page.insert_text((72, 100 + i * 9), word, fontsize=11)
    path = tmp_path / "t.pdf"
    doc.save(path)
    ed = Editor(path)
    ed.replace(0, [(find(ed, "middle"), "new")])
    text = ed.doc[0].get_text()
    assert "Aygj top" in text and "Aygj last" in text and "middle" not in text


def test_add_text(invoice, tmp_path):
    ed = Editor(invoice)
    ed.add_text(0, pymupdf.Point(300, 120), "PAID")
    ed.save(tmp_path / "o.pdf")
    unit = find(Editor(tmp_path / "o.pdf"), "PAID")
    assert unit.size == pytest.approx(11) and abs(unit.rect.x0 - 300) < 1


def test_form_fields(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    specs = [
        (pymupdf.PDF_WIDGET_TYPE_TEXT, "name", "old", None),
        (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "agree", False, None),
        (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, "size", "S", ["S", "M"]),
    ]
    for i, (kind, name, value, choices) in enumerate(specs):
        w = pymupdf.Widget()
        w.rect = pymupdf.Rect(72, 72 + 40 * i, 200, 92 + 40 * i)
        w.field_type, w.field_name, w.field_value = kind, name, value
        if choices:
            w.choice_values = choices
        page.add_widget(w)
    path = tmp_path / "f.pdf"
    doc.save(path)
    ed = Editor(path)
    assert ed.units(0) == []  # field contents are not page text
    for field, value in zip(ed.fields(0), ["new", True, "M"]):
        ed.set_field(0, field.xref, value)
    ed.save(tmp_path / "o.pdf")
    assert [f.value for f in Editor(tmp_path / "o.pdf").fields(0)] == ["new", True, "M"]


def scan_pdf(path, hidden=False):
    src = pymupdf.open()
    page = src.new_page(width=400, height=200)
    page.draw_rect(page.rect, color=None, fill=(0.95, 0.93, 0.85))
    page.insert_text((40, 60), "Invoice for services", fontsize=16)
    page.insert_text((40, 120), "Customer", fontsize=16)
    page.insert_text((200, 120), "Jonathan", fontsize=16)
    pix = page.get_pixmap(dpi=200)
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=200)
    page.insert_image(page.rect, pixmap=pix)
    if hidden:
        page.insert_text((200, 120), "Jonathan", fontsize=16, render_mode=3)
    doc.save(path)


@pytest.mark.parametrize("hidden", [False, True])
def test_scan(tmp_path, hidden):
    path = tmp_path / "s.pdf"
    scan_pdf(path, hidden)
    ed = Editor(path)
    assert ed.read_scan(0) > 0
    ed.replace(0, [(find(ed, "Jonathan"), "Margaret")])
    ed.save(tmp_path / "o.pdf")

    # Read the saved picture on its own, without the text drawn over it.
    out = pymupdf.open(tmp_path / "o.pdf")
    assert "Jonathan" not in out[0].get_text()
    image = pymupdf.Pixmap(out, out[0].get_images()[0][0])
    bare = pymupdf.open()
    bare.new_page(width=400, height=200).insert_image((0, 0, 400, 200), pixmap=image)
    bare.save(tmp_path / "bare.pdf")
    seen = Editor(tmp_path / "bare.pdf")
    seen.read_scan(0)
    words = " ".join(u.text for u in seen.units(0))
    assert "Jonathan" not in words and "Customer" in words

    flat = pymupdf.open()
    flat.new_page(width=400, height=200).insert_image((0, 0, 400, 200), pixmap=out[0].get_pixmap(dpi=200))
    flat.save(tmp_path / "flat.pdf")
    seen = Editor(tmp_path / "flat.pdf")
    seen.read_scan(0)
    assert "Margaret" in " ".join(u.text for u in seen.units(0))


LOREM = ["The quick brown fox jumps over the lazy", "dog while the invoice waits on the desk", "for somebody to pay it."]


def paragraph_pdf(path, next_y):
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(LOREM):
        page.insert_text((72, 100 + i * 14), line, fontsize=11)
    page.insert_text((72, next_y), "FOOTER", fontsize=11)
    doc.save(path)


def test_paragraph_grows_into_space(tmp_path):
    paragraph_pdf(tmp_path / "p.pdf", 400)
    ed = Editor(tmp_path / "p.pdf")
    para = next(p for p in ed.paragraphs(0) if "quick" in p.text)
    assert para.text == " ".join(LOREM)
    ed.rewrite(0, para, "Entirely different words are written here. " * 5)
    text = ed.doc[0].get_text()
    assert "quick" not in text and "FOOTER" in text and text.count("Entirely") == 5
    new = [u for u in ed.units(0) if u.text != "FOOTER"]
    assert len(new) > 3 and max(u.rect.x1 for u in new) <= para.rect.x1 + 1


def test_paragraph_shrinks_then_refuses(tmp_path):
    paragraph_pdf(tmp_path / "p.pdf", 148)
    ed = Editor(tmp_path / "p.pdf")
    para = next(p for p in ed.paragraphs(0) if "quick" in p.text)
    note = ed.rewrite(0, para, " ".join(LOREM) + " Please pay soon, thank you kindly.")
    assert "smaller" in note
    ed.undo()
    with pytest.raises(PdfError, match="room"):
        ed.rewrite(0, para, " ".join(LOREM) * 6)
    assert "quick" in ed.doc[0].get_text()


def test_address_keeps_line_breaks(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(["Acme Ltd", "12 Long Meadow Street", "Leeds"]):
        page.insert_text((72, 100 + i * 14), line)
    doc.save(tmp_path / "a.pdf")
    ed = Editor(tmp_path / "a.pdf")
    para = ed.paragraphs(0)[0]
    assert para.text == "Acme Ltd\n12 Long Meadow Street\nLeeds"
    ed.rewrite(0, para, para.text.replace("Leeds", "York"))
    assert [u.text for u in ed.units(0)] == ["Acme Ltd", "12 Long Meadow Street", "York"]


def test_paragraph_after_editing_one_line(tmp_path):
    paragraph_pdf(tmp_path / "p.pdf", 400)
    ed = Editor(tmp_path / "p.pdf")
    ed.replace(0, [(find(ed, "dog while"), "cat while the invoice waits on the desk")])
    para = next(p for p in ed.paragraphs(0) if "quick" in p.text)
    assert para.text == " ".join(LOREM).replace("dog", "cat")


def test_saved_file_stays_small(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "Name")
    doc.save(tmp_path / "s.pdf")
    ed = Editor(tmp_path / "s.pdf")
    ed.replace(0, [(find(ed, "Name"), "\u20b9 Rao")])  # needs a whole Windows font
    ed.save(tmp_path / "o.pdf")
    assert (tmp_path / "o.pdf").stat().st_size < 150_000
    assert "\u20b9 Rao" in Editor(tmp_path / "o.pdf").doc[0].get_text()


def rupee_pdf(path, drawn):
    """A currency sign stored apart from its number, as browsers do; drawn: as a shape under invisible text."""
    doc = pymupdf.open()
    page = doc.new_page()
    sign = pymupdf.Font(fontfile=r"C:\Windows\Fonts\arial.ttf")
    writer = pymupdf.TextWriter(page.rect)
    writer.append((394, 100), "\u20b9", font=sign, fontsize=11)
    writer.write_text(page, render_mode=3 if drawn else 0)
    if drawn:
        page.draw_circle((397, 96), 2.5, color=None, fill=(0, 0, 0))
    page.insert_text((400.2, 100), "118.00", fontname="hebo", fontsize=11)
    page.draw_line((380, 80), (380, 110))
    page.draw_line((380, 104), (440, 104))
    doc.save(path)


@pytest.mark.parametrize("drawn", [False, True])
@pytest.mark.parametrize("typed", ["5000.00", "\u20b95000.00"])
def test_separate_currency_sign_moves_with_its_number(tmp_path, drawn, typed):
    rupee_pdf(tmp_path / "r.pdf", drawn)
    ed = Editor(tmp_path / "r.pdf")
    before = ed.units(0)
    assert [u.text for u in before] == ["118.00"]
    ed.replace(0, [(before[0], typed)])
    after = ed.units(0)
    assert "".join(ed.doc[0].get_text().split()) == "\u20b95000.00"
    assert after[0].size == pytest.approx(11)  # not squeezed
    assert abs(after[-1].rect.x1 - before[0].rect.x1) < 0.5
    assert len(ed.doc[0].get_drawings()) == 2  # the drawn sign is gone, the table lines are not


def test_deleting_an_amount_removes_its_sign(tmp_path):
    rupee_pdf(tmp_path / "r.pdf", True)
    ed = Editor(tmp_path / "r.pdf")
    ed.replace(0, [(ed.units(0)[0], "")])
    assert ed.doc[0].get_text().strip() == "" and len(ed.doc[0].get_drawings()) == 2


@pytest.mark.parametrize("gone", ["QZW", "Q", " ", "ab"])
def test_removing_letters_does_not_move_the_rest(gone):
    """PyMuPDF 2.0 to 2.3 slide the rest of the line left, so requirements.txt pins an older version."""
    page = pymupdf.open().new_page()
    page.insert_text((72, 100), "ab QZW cd", fontsize=10)

    def letters():
        return [(c["c"], c["bbox"], c["origin"][0]) for b in page.get_text("rawdict")["blocks"]
                for line in b["lines"] for s in line["spans"] for c in s["chars"]]
    end = letters()[-1][2]
    for c, box, _ in letters():
        if c in gone:
            page.add_redact_annot(pymupdf.Rect(box) + (1, 5, -1, -5), cross_out=False)
    page.apply_redactions(images=0, graphics=0, text=0)
    assert letters()[-1][0] == "d" and abs(letters()[-1][2] - end) < 0.1
