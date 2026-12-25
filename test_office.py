# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import re
import zipfile
from collections import Counter
from xml.etree import ElementTree

import pymupdf
import pytest

import convert
from editor import Editor, PdfError
from test_marks import start

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
LONG = "The bakery opened its doors in the spring and people came from every street to try the bread. "


def row(page, y, cells, font="helv", color=(0, 0, 0)):
    """Two texts from the left, then amounts that end at the same place."""
    for i, (x, text) in enumerate(zip((60, 140, 430, 540), cells)):
        width = pymupdf.get_text_length(text, font, 10) if i > 1 else 0
        page.insert_text((x - width, y), text, fontname=font, fontsize=10, color=color)


def bill(doc, page):
    page.insert_text((60, 60), "Bill", fontname="hebo", fontsize=20)
    page.draw_rect((55, 85, 545, 107), color=None, fill=(0.1, 0.2, 0.5))
    row(page, 100, ("Code", "Item", "Each", "Total"), "hebo", (1, 1, 1))
    row(page, 125, ("0012", "Bread & <rolls>", "$1,250.00", "$2,500.00"))
    row(page, 150, ("0013", "=1+1", "$3.50", "($7.00)"))
    page.insert_text((60, 200), "Thank you.")


def word(path):
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(z.read(name))
        root = ElementTree.fromstring(z.read("word/document.xml"))
    return root, ["".join({"t": e.text or "", "tab": "\t", "br": "\n"}.get(e.tag[len(W):], "") for r in p.iter(W + "r") for e in r)
                  for p in root.iter(W + "p")]


def excel(path):
    """{sheet name: [[(text or number, format)]]}"""
    with zipfile.ZipFile(path) as z:
        looks = re.findall(r'formatCode="(.*?)"/>', z.read("xl/styles.xml").decode())
        names = [s.get("name") for s in ElementTree.fromstring(z.read("xl/workbook.xml")).iter(X + "sheet")]
        found = {}
        for i, name in enumerate(names, 1):
            root = ElementTree.fromstring(z.read(f"xl/worksheets/sheet{i}.xml"))
            assert not list(root.iter(X + "f"))
            found[name] = [[(c.find(X + "v").text, looks[int(c.get("s")) - 1].replace("&quot;", '"')) if c.get("t") is None
                            else c.find(f"{X}is/{X}t").text for c in r] for r in root.iter(X + "row")]
    return found


# ----- searchable scans -----

def scanned(tmp_path, build=bill):
    """A page that is only a picture of the text."""
    ed = start(tmp_path, build)
    doc = pymupdf.open()
    doc.new_page().insert_image(doc[0].rect, pixmap=ed.doc[0].get_pixmap(dpi=200))
    doc.save(tmp_path / "scan.pdf")
    return ed, Editor(tmp_path / "scan.pdf")


def test_make_searchable(tmp_path):
    ed, scan = scanned(tmp_path)
    look = scan.doc[0].get_pixmap().samples
    seen = []
    assert scan.make_searchable(seen.append) == (1, 0) and seen == [0]
    assert scan.doc[0].get_pixmap().samples == look
    for text in ("Thank", "Bread"):
        (a,), (b,) = ed.doc[0].search_for(text), scan.doc[0].search_for(text)
        assert max(abs(x - y) for x, y in zip(a, b)) < 5
    with pytest.raises(PdfError, match="already"):
        scan.make_searchable()
    count = len(scan.units(0))
    assert len({tuple(u.rect) for u in scan.units(0)}) == count
    scan.save(tmp_path / "o.pdf")
    assert Editor(tmp_path / "o.pdf").doc[0].search_for("Thank")
    scan.undo()
    assert not scan.doc[0].get_text().strip()


def test_searchable_scan_can_be_edited_and_blacked_out(tmp_path):
    _, scan = scanned(tmp_path)
    scan.read_scan(0)  # as after "Read this scan"
    scan.make_searchable()
    assert not scan.ocr.get(0)
    unit = next(u for u in scan.units(0) if "Thank" in u.text)
    scan.replace(0, [(unit, "Goodbye")])
    assert "Thank" not in scan.doc[0].get_text() and "Goodbye" in scan.doc[0].get_text()
    box = scan.doc[0].search_for("Bread")[0]
    scan.black_out(0, box + (-3, -3, 3, 3))
    scan.save(tmp_path / "o.pdf")
    page = Editor(tmp_path / "o.pdf").doc[0]
    assert "Bread" not in page.get_text()
    raw = pymupdf.Pixmap(page.parent, page.get_images()[0][0])
    zoom = raw.width / page.rect.width
    middle = (box.tl + box.br) / 2 * zoom
    around = {raw.pixel(int(middle.x) + dx, int(middle.y) + dy) for dx in range(-40, 40) for dy in range(-6, 6)}
    assert len(around) == 1  # nothing left in the picture itself


# ----- Excel -----

@pytest.mark.parametrize("text, expected", [
    ("1,250.00", ("1250.00", "#,##0.00")), ("$6.50", ("6.50", '"$"0.00')), ("\u20b91,25,000", ("125000", '"\u20b9"#,##0')),
    ("(12.50)", ("-12.50", "0.00")), ("-3", ("-3", "0")), ("- $4", ("-4", '"$"0')), ("18%", ("0.18", "0%")), ("12,5 %", ("0.125", "0.0%")),
    ("1.234,56 \u20ac", ("1234.56", '#,##0.00 "\u20ac"')), ("Rs. 500", ("500", '"Rs"0')), ("1\u00a0250,00", ("1250.00", "#,##0.00")),
    ("0.125", ("0.125", "0.000")), ("7", ("7", "0")), ("1,250", ("1250", "#,##0")),
    *((t, None) for t in ("0012", "1.250", "Website 2", "2 rolls", "A4", "01/03/2026", "12.05.2026", "+44 20 7946", "1234567890123456",
                          "3-4", "1 12", "1 250", "10:30", "(5", "", "-", "=1+1", "1,2,3", "#5", "v2")),
])
def test_only_clear_amounts_become_numbers(text, expected):
    assert convert._value(text) == expected


def test_excel(tmp_path):
    ed = start(tmp_path, bill)
    assert convert.to_excel(ed, tmp_path / "o.xlsx") == (1, "")
    money = '"$"#,##0.00'
    assert excel(tmp_path / "o.xlsx") == {"Page 1": [
        ["Code", "Item", "Each", "Total"], ["0012", "Bread & <rolls>", ("1250.00", money), ("2500.00", money)],
        ["0013", "=1+1", ("3.50", '"$"0.00'), ("-7.00", '"$"0.00')]]}
    assert not ed.dirty


def test_table_over_two_pages_becomes_one_sheet(tmp_path):
    def build(doc, page):
        for part in range(2):
            page = page if part == 0 else doc.new_page()
            row(page, 100, ("Date", "Details", "Paid", "Left"), "hebo")
            for i in range(20):
                row(page, 120 + 20 * i, (f"{i + 1:02}/03/2026", f"Shop {part}", f"{i + 1}.00", "9.00"))
    count, _ = convert.to_excel(start(tmp_path, build), tmp_path / "o.xlsx")
    (name, rows), = excel(tmp_path / "o.xlsx").items()
    assert count == 1 and name == "Page 1-2" and len(rows) == 41


def test_boxed_table_with_joined_cells(tmp_path):
    def build(doc, page):
        for y in (100, 120, 140, 160):
            page.draw_line((60, y), (300, y))
        for x in (60, 180, 300):
            page.draw_line((x, 100), (x, 140))
        page.draw_line((60, 140), (60, 160)), page.draw_line((300, 140), (300, 160))
        for x, y, text in ((65, 114, "Name"), (185, 114, "Price"), (65, 134, "Rye"), (185, 134, "7"), (65, 154, "Prices until May")):
            page.insert_text((x, y), text)
    ed = start(tmp_path, build)
    convert.to_excel(ed, tmp_path / "o.xlsx")
    assert excel(tmp_path / "o.xlsx")["Page 1"] == [["Name", "Price"], ["Rye", ("7", "0")], ["Prices until May"]]
    convert.to_word(ed, tmp_path / "o.docx")
    root, _ = word(tmp_path / "o.docx")
    assert [s.get(W + "val") for s in root.iter(W + "gridSpan")] == ["2"]


def test_excel_without_tables(tmp_path):
    ed = start(tmp_path, lambda doc, page: page.insert_text((72, 100), "Only a line"))
    with pytest.raises(PdfError, match="No tables"):
        convert.to_excel(ed, tmp_path / "o.xlsx")
    assert not (tmp_path / "o.xlsx").exists()


# ----- Word -----

def test_word(tmp_path):
    ed = start(tmp_path, bill)
    assert convert.to_word(ed, tmp_path / "o.docx") == ""
    root, texts = word(tmp_path / "o.docx")
    want = Counter(ed.doc[0].get_text().split())
    assert Counter(" ".join(texts).split()) == want
    assert len(list(root.iter(W + "tbl"))) == 1 and len(list(root.iter(W + "tr"))) == 3
    assert [s.get(W + "val") for s in root.iter(W + "pStyle")] == ["Heading1"]
    assert "1A3380" in {s.get(W + "fill") for s in root.iter(W + "shd")}  # or the white headings would vanish


def test_wrapped_lines_become_one_paragraph_and_columns_stay_apart(tmp_path):
    def build(doc, page):
        page.insert_text((60, 60), "A long day at the bakery", fontsize=24)
        for x, name in ((60, "left"), (320, "right")):
            page.insert_htmlbox((x, 110, x + 225, 600), f"<p>One {name}. {LONG * 4}</p><p>Two {name}. {LONG * 4}</p>")
    ed = start(tmp_path, build)
    convert.to_word(ed, tmp_path / "o.docx")
    root, texts = word(tmp_path / "o.docx")
    body = [t for t in texts if t]
    assert not list(root.iter(W + "tbl"))
    assert [" ".join(t.split()[:2]) for t in body] == ["A long", "One left.", "Two left.", "One right.", "Two right."]
    assert body[1] == "One left. " + (LONG * 4).strip()


def test_address_lines_stay_apart(tmp_path):
    def build(doc, page):
        for i, text in enumerate(("Bill to: John Smith", "12 Long Meadow Street", "Leeds")):
            page.insert_text((60, 100 + 14 * i), text)
    convert.to_word(start(tmp_path, build), tmp_path / "o.docx")
    assert "Bill to: John Smith\n12 Long Meadow Street\nLeeds" in word(tmp_path / "o.docx")[1]


def test_form_control_characters_and_pictures(tmp_path):
    def build(doc, page):
        w = pymupdf.Widget()
        w.field_type, w.field_name, w.field_value, w.rect = pymupdf.PDF_WIDGET_TYPE_TEXT, "a", "Maya\x01 Collins", pymupdf.Rect(60, 100, 260, 120)
        page.add_widget(w)
        see = pymupdf.Pixmap(pymupdf.Pixmap(pymupdf.csRGB, 20, 20, b"\xc8\x32\x32" * 400, False), 1)
        see.set_alpha(bytes(200) + b"\xff" * 200)
        page.insert_image((60, 200, 160, 300), stream=see.tobytes("png"))
    convert.to_word(start(tmp_path, build), tmp_path / "o.docx")
    _, texts = word(tmp_path / "o.docx")
    assert "Maya Collins" in " ".join(texts)
    with zipfile.ZipFile(tmp_path / "o.docx") as z:
        picture = pymupdf.Pixmap(z.read("word/media/image1.png"))
    assert picture.alpha and picture.pixel(5, 2)[3] == 0 and picture.pixel(5, 15) == (200, 50, 50, 255)


def test_scans_and_passwords_are_mentioned(tmp_path):
    _, scan = scanned(tmp_path)
    scan.set_password("x")
    note = convert.to_word(scan, tmp_path / "o.docx")
    assert "Page 1 has a large picture" in note and "no password" in note
    scan.make_searchable()
    assert "picture" not in convert.to_word(scan, tmp_path / "p.docx")
    with zipfile.ZipFile(tmp_path / "p.docx") as z:
        assert not [n for n in z.namelist() if "media" in n]  # the text, not the text and its picture
    assert "2,500.00" in " ".join(word(tmp_path / "p.docx")[1])


def test_never_over_the_original(tmp_path):
    ed = start(tmp_path, bill)
    for save in (convert.to_word, convert.to_excel):
        with pytest.raises(PdfError, match="original"):
            save(ed, tmp_path / "in.pdf")


def test_split_words_and_bullets(tmp_path):
    def build(doc, page):
        for i, text in enumerate(("The bakery will open its new and very large side door in the sum-", "mer of next year.")):
            page.insert_text((60, 100 + 14 * i), text)
        page.insert_text((60, 160), "1."), page.insert_text((85, 160), "Come to the side door of the shop on Mill Lane in the morning and")
        page.insert_text((85, 174), "ring the bell.")
        page.insert_text((60, 230), "Left or right hand?")
        for i, text in enumerate(("Please take your bread and rolls from the counter on the left-", "hand side.")):
            page.insert_text((60, 300 + 14 * i), text)
    convert.to_word(start(tmp_path, build), tmp_path / "o.docx")
    _, texts = word(tmp_path / "o.docx")
    assert "Please take your bread and rolls from the counter on the left-hand side." in texts
    assert "The bakery will open its new and very large side door in the summer of next year." in texts
    assert "1. Come to the side door of the shop on Mill Lane in the morning and ring the bell." in texts


def test_scan_with_a_page_number_keeps_its_picture(tmp_path):
    _, scan = scanned(tmp_path)
    scan.number_pages("Page {n}", "bottom centre")
    assert "Page 1 has a large picture" in convert.to_word(scan, tmp_path / "o.docx")
    root, texts = word(tmp_path / "o.docx")
    assert b"behindDoc" in zipfile.ZipFile(tmp_path / "o.docx").read("word/document.xml") and "Page 1" in texts
    with pytest.raises(PdfError, match="Make scans searchable"):
        convert.to_excel(scan, tmp_path / "o.xlsx")
    scan.make_searchable()
    assert convert.to_word(scan, tmp_path / "p.docx") == "" and convert.to_excel(scan, tmp_path / "p.xlsx")[0] == 1
    assert "media" not in " ".join(zipfile.ZipFile(tmp_path / "p.docx").namelist())
    texts = " ".join(word(tmp_path / "p.docx")[1])
    assert "Page 1" in texts and texts.count("2,500.00") == 1


def test_small_picture_with_hidden_words_stays_a_picture(tmp_path):
    ed, _ = scanned(tmp_path)

    def build(doc, page):
        page.insert_text((60, 60), "A letter with a small picture")
        page.insert_image((60, 100, 260, 300), pixmap=ed.doc[0].get_pixmap(dpi=200, clip=(50, 40, 250, 240)))
    letter = start(tmp_path, build)
    letter.make_searchable()
    convert.to_word(letter, tmp_path / "o.docx")
    assert "Bill" not in " ".join(word(tmp_path / "o.docx")[1])
    assert "word/media/image1.png" in zipfile.ZipFile(tmp_path / "o.docx").namelist()


def test_sideways_text_is_mentioned(tmp_path):
    def build(doc, page):
        page.insert_text((60, 60), "Level"), page.insert_text((300, 400), "Sideways", rotate=90)
    ed = start(tmp_path, build)
    assert "Sideways text on page 1" in convert.to_word(ed, tmp_path / "o.docx")
    ed.rotate([0])
    convert.to_word(ed, tmp_path / "p.docx")
    assert "Sideways" in word(tmp_path / "p.docx")[1]


def test_close_numbers_are_not_joined(tmp_path):
    def build(doc, page):
        for i in range(3):
            for x, text in ((60, "Rye"), (200, "1"), (212, "250")):
                page.insert_text((x, 100 + 20 * i), text, fontsize=10)
    convert.to_excel(start(tmp_path, build), tmp_path / "o.xlsx")
    assert "1250" not in str(excel(tmp_path / "o.xlsx"))


def test_export_does_not_change_how_pages_are_read(tmp_path):
    ed = start(tmp_path, bill)
    before = str(ed.units(0))
    convert.to_excel(ed, tmp_path / "o.xlsx"), convert.to_word(ed, tmp_path / "o.docx")
    assert str(Editor(tmp_path / "in.pdf").units(0)) == before == str(ed.units(0))


def test_invoice_in_a_frame(tmp_path):
    """Details side by side in one wide box, and several amounts in another, with a stamp on top."""
    def build(doc, page):
        for y in (80, 150, 180, 260, 290):
            page.draw_line((50, y), (550, y))
        for x in (50, 550):
            page.draw_line((x, 80), (x, 290))
        for x in (350, 450):
            page.draw_line((x, 150), (x, 290))
        for x, y, text in ((70, 105, "Order ID: 77"), (380, 105, "Name: Maya Collins"), (70, 125, "Date: 20-12-2026"), (380, 125, "City: Leeds"),
                           (70, 170, "Item"), (380, 170, "Qty"), (480, 170, "Amount"), (70, 200, "Booking"), (395, 200, "1"), (70, 222, "Subtotal"),
                           (70, 244, "Tax"), (70, 280, "Total")):
            page.insert_text((x, y), text)
        for y, text in ((200, "\xa3100.00"), (222, "\xa3100.00"), (244, "\xa318.00"), (280, "\xa3118.00")):
            page.insert_text((540 - pymupdf.get_text_length(text), y), text)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 30, 30), False)
        pix.clear_with(120)
        page.insert_image((250, 90, 300, 140), pixmap=pix)
    ed = start(tmp_path, build)
    convert.to_excel(ed, tmp_path / "o.xlsx")
    money = '"\xa3"0.00'
    assert excel(tmp_path / "o.xlsx")["Page 1"] == [
        ["Order ID: 77", "Name: Maya Collins"], ["Date: 20-12-2026", "City: Leeds"], ["Item", "Qty", "Amount"],
        ["Booking", ("1", "0"), ("100.00", money)], ["Subtotal", ("100.00", money)], ["Tax", ("18.00", money)], ["Total", ("118.00", money)]]
    convert.to_word(ed, tmp_path / "o.docx")
    root, texts = word(tmp_path / "o.docx")
    assert "Order ID: 77\tName: Maya Collins" in texts and len(list(root.iter(W + "tr"))) == 6
    assert b"behindDoc" in zipfile.ZipFile(tmp_path / "o.docx").read("word/document.xml")
