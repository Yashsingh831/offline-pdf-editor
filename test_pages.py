# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import pymupdf
import pytest

from editor import Editor, NeedsPassword, PdfError

AES = pymupdf.PDF_ENCRYPT_AES_256


def make(path, tag, count, **protection):
    doc = pymupdf.open()
    for i in range(count):
        page = doc.new_page()
        page.insert_text((72, 100), f"{tag}{i} text")
        w = pymupdf.Widget()
        w.rect, w.field_type = pymupdf.Rect(72, 200, 200, 220), pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name, w.field_value = f"f{i}", f"{tag}secret{i}"
        page.add_widget(w)
    doc.set_toc([[1, f"{tag}mark{i}", i + 1] for i in range(count)])
    doc.save(path, **protection)
    return path


def names(doc):
    return [page.get_text().split()[0] for page in doc]


def everything(doc):
    parts = []
    for x in range(1, doc.xref_length()):
        parts.append(doc.xref_object(x).encode())
        if doc.xref_is_stream(x):
            parts.append(doc.xref_stream(x) or b"")
    return b"".join(parts)


def page_objects(doc):
    return sum(doc.xref_get_key(x, "Type")[1] == "/Page" for x in range(1, doc.xref_length()))


def test_reorder_and_delete(tmp_path):
    ed = Editor(make(tmp_path / "a.pdf", "A", 5))
    looks = [p.get_pixmap().samples for p in ed.doc]
    ed.arrange([4, 0, 3, 2])
    assert [p.get_pixmap().samples for p in ed.doc] == [looks[i] for i in (4, 0, 3, 2)]
    ed.save(tmp_path / "o.pdf")
    out = pymupdf.open(tmp_path / "o.pdf")
    assert names(out) == ["A4", "A0", "A3", "A2"] and page_objects(out) == 4
    assert out.is_form_pdf == 4  # still fillable
    assert [w.field_value for p in out for w in p.widgets()] == ["Asecret4", "Asecret0", "Asecret3", "Asecret2"]
    assert sorted((t[1], t[2]) for t in out.get_toc()) == [("Amark0", 2), ("Amark2", 4), ("Amark3", 3), ("Amark4", 1)]
    left = everything(out)
    assert b"Asecret1" not in left and b"Amark1" not in left
    ed.undo()
    assert names(ed.doc) == ["A0", "A1", "A2", "A3", "A4"]
    with pytest.raises(PdfError, match="at least one"):
        ed.arrange([])


def test_deleting_part_of_a_shared_field(tmp_path):
    """One answer shown on two pages stays while either page does."""
    doc = pymupdf.open(make(tmp_path / "a.pdf", "A", 3))
    first, second = (next(doc[i].widgets()).xref for i in (0, 1))
    parent = doc.get_new_xref()
    doc.update_object(parent, f"<</FT/Tx/T(shared)/V(SHAREDVALUE)/Kids[{first} 0 R {second} 0 R]>>")
    for x in (first, second):
        for key in ("T", "V", "FT"):
            doc.xref_set_key(x, key, "null")
        doc.xref_set_key(x, "Parent", f"{parent} 0 R")
    third = next(doc[2].widgets()).xref
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm/Fields", f"[{parent} 0 R {third} 0 R]")
    doc.save(tmp_path / "s.pdf")
    ed = Editor(tmp_path / "s.pdf")
    ed.extract([0, 2], tmp_path / "one.pdf")
    ed.extract([2], tmp_path / "none.pdf")
    one = pymupdf.open(tmp_path / "one.pdf")
    assert next(one[0].widgets()).field_value == "SHAREDVALUE"
    assert b"SHAREDVALUE" not in everything(pymupdf.open(tmp_path / "none.pdf"))


def test_deleted_page_of_a_tagged_pdf_is_gone(tmp_path):
    doc = pymupdf.open(make(tmp_path / "a.pdf", "A", 2))
    root, tree = doc.pdf_catalog(), doc.get_new_xref()
    marks = [doc.get_new_xref(), doc.get_new_xref()]
    for i, x in enumerate(marks):
        doc.update_object(x, f"<</Type/StructElem/S/P/P {tree} 0 R/Pg {doc[i].xref} 0 R/ActualText(spoken{i})>>")
    doc.update_object(tree, f"<</Type/StructTreeRoot/K[{marks[0]} 0 R {marks[1]} 0 R]>>")
    doc.xref_set_key(root, "StructTreeRoot", f"{tree} 0 R")
    doc.xref_set_key(root, "OpenAction", f"[{doc[1].xref} 0 R /Fit]")
    doc.save(tmp_path / "t.pdf")
    ed = Editor(tmp_path / "t.pdf")
    ed.arrange([0])
    ed.save(tmp_path / "o.pdf")
    out = pymupdf.open(tmp_path / "o.pdf")
    left = everything(out)
    assert page_objects(out) == 1 and b"spoken0" in left and b"spoken1" not in left and b"A1 text" not in left


def test_pages_that_inherit_their_size(tmp_path):
    doc = pymupdf.open(make(tmp_path / "a.pdf", "A", 3))
    parent = int(doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0])
    doc.xref_set_key(parent, "MediaBox", "[0 0 300 842]")
    for page in list(doc):
        doc.xref_set_key(page.xref, "MediaBox", "null")
    doc.save(tmp_path / "i.pdf")
    ed = Editor(tmp_path / "i.pdf")
    ed.arrange([2, 1])
    assert names(ed.doc) == ["A2", "A1"] and all(p.rect.width == 300 for p in ed.doc)


def test_rotate_looks_the_same_as_turning_the_page(tmp_path):
    doc = pymupdf.open(make(tmp_path / "a.pdf", "A", 2))
    doc[0].add_highlight_annot((72, 90, 120, 105))
    doc[0].set_cropbox((20, 30, 500, 700))
    doc.save(tmp_path / "c.pdf")
    ed = Editor(tmp_path / "c.pdf")
    before = ed.doc[0].get_pixmap().samples
    for angle in (90, 180, 270):
        turned = pymupdf.open(tmp_path / "c.pdf")
        turned[0].set_rotation(angle)
        turned.save(tmp_path / f"{angle}.pdf")
        want = turned[0].get_pixmap()
        ed.rotate([0])
        for got in (ed.doc[0].get_pixmap(), Editor(tmp_path / f"{angle}.pdf").doc[0].get_pixmap()):
            assert (got.width, got.height) == (want.width, want.height)
            differ = sum(abs(a - b) > 60 for a, b in zip(got.samples, want.samples))
            if differ >= 0.002 * len(got.samples):
                got.save(tmp_path / "got.png"), want.save(tmp_path / "want.png")
            assert differ < 0.002 * len(got.samples), (angle, differ, len(got.samples), tmp_path)
    ed.rotate([0])
    assert sum(abs(a - b) > 60 for a, b in zip(ed.doc[0].get_pixmap().samples, before)) < 0.002 * len(before)
    unit = next(u for u in ed.units(0) if "A0" in u.text)
    ed.replace(0, [(unit, "new words")])
    assert "new words" in ed.doc[0].get_text()


def test_insert(tmp_path):
    ed = Editor(make(tmp_path / "a.pdf", "A", 2))
    ed.ocr = {1: ["marker"]}
    make(tmp_path / "b.pdf", "B", 2)
    assert ed.insert(tmp_path / "b.pdf", 1) == (2, "")
    assert names(ed.doc) == ["A0", "B0", "B1", "A1"] and ed.ocr == {3: ["marker"]}
    ed.insert(tmp_path / "b.pdf", 4)
    assert names(ed.doc)[-1] == "B1"
    with pytest.raises(PdfError, match="original"):
        ed.save(tmp_path / "b.pdf")
    ed.ocr = {}
    ed.save(tmp_path / "o.pdf")
    out = pymupdf.open(tmp_path / "o.pdf")
    assert [w.field_value for p in out for w in p.widgets()][:4] == ["Asecret0", "Bsecret0", "Bsecret1", "Asecret1"]
    assert out.is_form_pdf == 6


def opens(path, password):
    doc = pymupdf.open(path)
    return doc.authenticate(password) if password else not doc.needs_pass


def test_password_is_kept(tmp_path):
    path = make(tmp_path / "a.pdf", "A", 3, encryption=AES, user_pw="user", owner_pw="owner")
    with pytest.raises(NeedsPassword, match="protected"):
        Editor(path)
    with pytest.raises(NeedsPassword, match="not right"):
        Editor(path, "wrong")
    ed = Editor(path, "user")
    ed.replace(0, [(ed.units(0)[0], "changed")])
    ed.undo()
    ed.arrange([1, 0])
    ed.replace(1, [(ed.units(1)[0], "changed")])
    ed.save(tmp_path / "o.pdf")
    ed.extract([1], tmp_path / "x.pdf")
    for name in ("o.pdf", "x.pdf"):
        assert not opens(tmp_path / name, "") and not opens(tmp_path / name, "wrong")
        assert opens(tmp_path / name, "user") and opens(tmp_path / name, "owner")
    assert "changed" in Editor(tmp_path / "x.pdf", "user").doc[0].get_text()


def test_owner_restriction_is_respected_and_kept(tmp_path):
    path = make(tmp_path / "a.pdf", "A", 1, encryption=AES, owner_pw="owner", permissions=pymupdf.PDF_PERM_PRINT)
    with pytest.raises(NeedsPassword, match="owner"):
        Editor(path)
    ed = Editor(path, "owner")
    ed.replace(0, [(ed.units(0)[0], "changed")])
    ed.save(tmp_path / "o.pdf")
    with pytest.raises(NeedsPassword, match="owner"):
        Editor(tmp_path / "o.pdf")


def test_adding_a_protected_file_warns(tmp_path):
    ed = Editor(make(tmp_path / "a.pdf", "A", 1))
    make(tmp_path / "b.pdf", "B", 1, encryption=AES, user_pw="u", owner_pw="o")
    with pytest.raises(NeedsPassword):
        ed.insert(tmp_path / "b.pdf", 1)
    assert not ed.dirty
    count, note = ed.insert(tmp_path / "b.pdf", 1, "u")
    assert count == 1 and "password" in note
    ed.save(tmp_path / "o.pdf")
    assert names(pymupdf.open(tmp_path / "o.pdf")) == ["A0", "B0"]


def test_extract_leaves_the_document_alone(tmp_path):
    ed = Editor(make(tmp_path / "a.pdf", "A", 3))
    ed.extract([2, 0], tmp_path / "x.pdf")
    assert names(pymupdf.open(tmp_path / "x.pdf")) == ["A2", "A0"]
    assert names(ed.doc) == ["A0", "A1", "A2"] and not ed.dirty
    with pytest.raises(PdfError, match="original"):
        ed.extract([0], tmp_path / "a.pdf")


def test_moving_between_groups_that_share_settings(tmp_path):
    """Real PDFs keep pages in groups, and pages can take their size and fonts from the group."""
    doc = pymupdf.open()
    for i in range(4):
        page = doc.new_page(width=300 + 100 * (i > 1), height=500)
        page.insert_text((30, 60), f"N{i} words", fontname="helv" if i < 2 else "cour", fontsize=20)
    top = int(doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0])
    groups = []
    for first in (0, 2):
        group, pair = doc.get_new_xref(), [doc[first].xref, doc[first + 1].xref]
        shared = {k: doc.xref_get_key(pair[0], k)[1] for k in ("MediaBox", "Resources")}
        doc.update_object(group, f"<</Type/Pages/Count 2/Parent {top} 0 R/Kids[{pair[0]} 0 R {pair[1]} 0 R]"
                                 f"/MediaBox {shared['MediaBox']}/Resources {shared['Resources']}/Rotate 0>>")
        for x in pair:
            doc.xref_set_key(x, "MediaBox", "null")
            doc.xref_set_key(x, "Resources", "null")
            doc.xref_set_key(x, "Parent", f"{group} 0 R")
        groups.append(group)
    doc.xref_set_key(top, "Kids", f"[{groups[0]} 0 R {groups[1]} 0 R]")
    doc.save(tmp_path / "n.pdf")
    ed = Editor(tmp_path / "n.pdf")
    looks = [p.get_pixmap().samples for p in ed.doc]
    assert len({len(x) for x in looks}) == 2 and all(min(x) < 100 for x in looks)
    for order in ([3, 0, 2, 1], [2, 1]):
        ed.arrange(order)
        out = tmp_path / f"o{len(order)}.pdf"
        ed.save(out)
        for doc in (ed.doc, pymupdf.open(out)):
            assert [p.get_pixmap().samples for p in doc] == [looks[i] for i in order]
        ed.undo()


@pytest.mark.parametrize("inherited", [False, True])
def test_deleted_image_is_gone_even_if_listed_for_every_page(tmp_path, inherited):
    doc = pymupdf.open()
    for shade in (50, 200):
        pix = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 20 + shade, 20), False)
        pix.clear_with(shade)
        doc.new_page().insert_image((50, 50, 150, 150), pixmap=pix)
    images = [doc.get_page_images(i)[0] for i in (0, 1)]
    both = "<</XObject<<" + "".join(f"/I{i} {im[0]} 0 R" for i, im in enumerate(images)) + ">>>>"
    shared = doc.get_new_xref()
    doc.update_object(shared, both)
    for i in (0, 1):
        x = doc[i].get_contents()[-1]
        doc.update_stream(x, f"q 100 0 0 100 50 600 cm /I{i} Do Q".encode())
        doc.xref_set_key(doc[i].xref, "Contents", f"{x} 0 R")
        doc.xref_set_key(doc[i].xref, "Resources", "null" if inherited else f"{shared} 0 R")
    if inherited:
        doc.xref_set_key(int(doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0]), "Resources", both)
    doc.save(tmp_path / "s.pdf")
    ed = Editor(tmp_path / "s.pdf")
    look = ed.doc[0].get_pixmap().samples
    ed.arrange([0])
    ed.save(tmp_path / "o.pdf")
    out = pymupdf.open(tmp_path / "o.pdf")
    assert out[0].get_pixmap().samples == look and min(look) < 60
    widths = [out.xref_get_key(x, "Width")[1] for x in range(1, out.xref_length())
              if out.xref_get_key(x, "Subtype")[1] == "/Image"]
    assert widths == ["70"]


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_every_kind_of_mark_survives_a_sideways_page(tmp_path, angle):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "sideways words")
    page.add_highlight_annot((72, 90, 120, 105))
    page.add_underline_annot((122, 90, 160, 105))
    page.add_line_annot((50, 200), (150, 260))
    page.add_polygon_annot([(200, 200), (260, 210), (230, 260)])
    page.add_ink_annot([[(300, 200), (320, 240), (360, 210)], [(300, 260), (350, 270)]])
    page.add_rect_annot((50, 300, 120, 340))
    page.add_freetext_annot((50, 400, 200, 440), "typed note")
    page.add_stamp_annot((300, 400, 450, 450))
    page.set_rotation(angle)
    doc.save(tmp_path / "m.pdf")
    want = pymupdf.open(tmp_path / "m.pdf")[0].get_pixmap()
    ed = Editor(tmp_path / "m.pdf")
    ed.save(tmp_path / "o.pdf")
    got = pymupdf.open(tmp_path / "o.pdf")[0].get_pixmap()
    assert ed.doc[0].rotation == 0 and (got.width, got.height) == (want.width, want.height)
    got.save(tmp_path / "got.png"), want.save(tmp_path / "want.png")
    assert sum(abs(a - b) > 60 for a, b in zip(got.samples, want.samples)) < 0.001 * len(want.samples), tmp_path
    assert len(list(ed.doc[0].annots())) == 8


def test_comment_on_a_sideways_page_stays_beside_its_words(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "word")
    page.add_text_annot((72, 100), "note")
    page.set_rotation(90)
    doc.save(tmp_path / "m.pdf")
    page = Editor(tmp_path / "m.pdf").doc[0]
    note, word = next(page.annots()), page.get_text("words")[0]
    corner = note.rect.tl
    assert note.info["content"] == "note" and abs(corner - pymupdf.Rect(word[:4]).tl) < 25


def test_form_settings_kept_in_their_own_object(tmp_path):
    """As most form programs write them: the form, and a field above the boxes, are separate objects."""
    doc = pymupdf.open(make(tmp_path / "a.pdf", "A", 2))
    boxes = [next(doc[i].widgets()).xref for i in (0, 1)]
    form, parent, xfa = (doc.get_new_xref() for _ in range(3))
    doc.update_object(parent, f"<</FT/Tx/T(top)/V(TOPVALUE)/Kids[{boxes[0]} 0 R]>>")
    for key in ("T", "V", "FT"):
        doc.xref_set_key(boxes[0], key, "null")
    doc.xref_set_key(boxes[0], "Parent", f"{parent} 0 R")
    doc.update_object(xfa, "<<>>")
    doc.update_stream(xfa, b"<n>TOPVALUE</n>")
    doc.update_object(form, f"<</Fields[{parent} 0 R {boxes[1]} 0 R]/XFA {xfa} 0 R/DA(/Helv 0 Tf 0 g)>>")
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"{form} 0 R")
    doc.save(tmp_path / "f.pdf")
    ed = Editor(tmp_path / "f.pdf")
    ed.black_out(0, pymupdf.Rect(60, 190, 210, 230))
    ed.save(tmp_path / "o.pdf")
    out = pymupdf.open(tmp_path / "o.pdf")
    assert b"TOPVALUE" not in everything(out) and next(out[1].widgets()).field_value == "Asecret1"
    ed.undo()
    ed.arrange([1])
    assert next(ed.doc[0].widgets()).field_value == "Asecret1"
