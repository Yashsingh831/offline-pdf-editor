# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import os

import pymupdf
import pytest

import editor
from editor import Editor, NeedsPassword, PdfError, pictures_to_pdf
from test_marks import photo, start

AES = pymupdf.PDF_ENCRYPT_AES_256


def hello(doc, page):
    page.insert_text((72, 100), "Hello there")
    doc.new_page().insert_text((72, 100), "Second page")


def protected(tmp_path, user, owner, **more):
    doc = pymupdf.open()
    hello(doc, doc.new_page())
    doc.save(tmp_path / "p.pdf", encryption=AES, user_pw=user, owner_pw=owner, **more)
    return tmp_path / "p.pdf"


# ----- passwords -----

@pytest.mark.parametrize("word", ["simple", "with space \u20b9\u00e9", "x" * 40])
def test_set_password(tmp_path, word):
    ed = start(tmp_path, hello)
    ed.set_password(word)
    assert ed.dirty and ed.copy_protected
    ed.save(tmp_path / "o.pdf")
    ed.extract([1], tmp_path / "part.pdf")
    for name, count in (("o.pdf", 2), ("part.pdf", 1)):
        assert b"Hello" not in (tmp_path / name).read_bytes()
        with pytest.raises(NeedsPassword):
            Editor(tmp_path / name)
        with pytest.raises(NeedsPassword):
            Editor(tmp_path / name, word[:-1])
        again = Editor(tmp_path / name, word)
        assert again.doc.page_count == count and again.owner
        assert "256" in again.doc.metadata["encryption"]
    ed.add_text(0, pymupdf.Point(72, 300), "more")  # editing goes on as before
    ed.undo(), ed.undo()
    assert not ed.copy_protected
    ed.save(tmp_path / "plain.pdf")
    assert not pymupdf.open(tmp_path / "plain.pdf").needs_pass


def test_change_and_remove_password(tmp_path):
    path = protected(tmp_path, "old", "old")
    ed = Editor(path, "old")
    ed.set_password("new")
    ed.save(tmp_path / "n.pdf")
    with pytest.raises(NeedsPassword):
        Editor(tmp_path / "n.pdf", "old")
    ed = Editor(tmp_path / "n.pdf", "new")
    ed.set_password("")
    ed.save(tmp_path / "none.pdf")
    out = pymupdf.open(tmp_path / "none.pdf")
    assert not out.needs_pass and not out.metadata["encryption"] and "Hello there" in out[0].get_text()
    assert pymupdf.open(path).needs_pass  # the original


@pytest.mark.parametrize("user", ["reader", ""])
def test_only_the_owner_can_change_protection(tmp_path, user):
    ed = Editor(protected(tmp_path, user, "boss"), user)
    for owner in ("", "reader", "wrong"):
        with pytest.raises(NeedsPassword):
            ed.set_password("", owner)
    assert not ed.dirty and ed.copy_protected
    ed.set_password("", "boss")
    ed.save(tmp_path / "o.pdf")
    assert not pymupdf.open(tmp_path / "o.pdf").metadata["encryption"]
    ed.undo()
    ed.save(tmp_path / "kept.pdf")
    kept = pymupdf.open(tmp_path / "kept.pdf")
    assert kept.authenticate("boss") & 4 and bool(kept.needs_pass) == bool(user)


def test_too_long_password(tmp_path):
    ed = start(tmp_path, hello)
    for word in ("x" * 41, "\u20b9" * 14):
        with pytest.raises(PdfError, match="too long"):
            ed.set_password(word)
    assert not ed.dirty


# ----- smaller -----

def with_photo(tmp_path):
    small = pymupdf.Pixmap(pymupdf.csRGB, 240, 160, os.urandom(240 * 160 * 3), False)
    big = pymupdf.Pixmap(small, 2400, 1600, None)

    def build(doc, page):
        page.insert_text((72, 40), "Words stay sharp")
        page.insert_image((50, 50, 350, 250), stream=big.tobytes("jpeg"))
    return start(tmp_path, build)


def test_smaller_copy(tmp_path):
    ed = with_photo(tmp_path)
    was = ed.doc[0].get_pixmap(dpi=60).samples
    sizes = []
    for dots in (150, 96):
        before, after = ed.save_smaller(tmp_path / f"{dots}.pdf", dots)
        assert after == (tmp_path / f"{dots}.pdf").stat().st_size and after < 0.5 * before
        out = pymupdf.open(tmp_path / f"{dots}.pdf")
        assert out[0].get_text() == ed.doc[0].get_text()
        assert abs(out[0].get_images()[0][2] - dots * 300 / 72) <= 1  # wide enough for the promised detail
        now = out[0].get_pixmap(dpi=60).samples
        assert sum(abs(a - b) for a, b in zip(was, now)) / len(was) < 6
        sizes.append(after)
    assert sizes[1] < sizes[0] and not ed.dirty
    assert ed.doc[0].get_images()[0][2] == 2400  # the open file keeps its full pictures


def test_smaller_copy_is_protected_too(tmp_path):
    ed = with_photo(tmp_path)
    ed.set_password("secret")
    ed.save_smaller(tmp_path / "s.pdf", 96)
    assert "Words stay" in Editor(tmp_path / "s.pdf", "secret").doc[0].get_text()
    ed = Editor(tmp_path / "s.pdf", "secret")
    with pytest.raises(PdfError, match="already"):
        ed.save_smaller(tmp_path / "t.pdf", 96)
    assert not (tmp_path / "t.pdf").exists()


@pytest.mark.parametrize("kind", ["see-through", "print"])
def test_smaller_special_pictures(tmp_path, kind):
    noise = pymupdf.Pixmap(pymupdf.csRGB, 24, 16, os.urandom(24 * 16 * 3), False)
    big = pymupdf.Pixmap(noise, 2400, 1600, None)
    if kind == "print":
        data = pymupdf.Pixmap(pymupdf.csCMYK, big).tobytes("jpeg")
    else:
        see = pymupdf.Pixmap(big, 1)
        see.set_alpha(bytes(2400 * 800) + b"\xff" * (2400 * 800))
        data = see.tobytes("png")

    def build(doc, page):
        page.draw_rect(page.rect, fill=(0.2, 0.8, 0.3))
        page.insert_image((50, 50, 350, 250), stream=data)
        page.insert_image((50, 350, 350, 550), stream=big.tobytes("png"))
    ed = start(tmp_path, build)
    before, after = ed.save_smaller(tmp_path / "o.pdf", 96)
    out = pymupdf.open(tmp_path / "o.pdf")
    assert editor._looks_like(ed.doc, out)
    assert sorted(i[2] for i in out[0].get_images()) == ([400, 2400] if kind == "print" else [400, 400])


def test_spoiled_pictures_are_never_saved(tmp_path, monkeypatch):
    ed = with_photo(tmp_path)

    def spoil(doc, dots):
        doc[0].draw_rect((50, 50, 120, 90), fill=(0, 0, 0))
        doc[0].delete_image(doc[0].get_images()[0][0])
    monkeypatch.setattr(editor, "_shrink_pictures", spoil)
    with pytest.raises(PdfError, match="already"):
        ed.save_smaller(tmp_path / "o.pdf", 96)
    assert not (tmp_path / "o.pdf").exists()


@pytest.mark.parametrize("how", [AES, pymupdf.PDF_ENCRYPT_AES_128, pymupdf.PDF_ENCRYPT_RC4_128])
def test_smaller_copy_of_a_protected_file_keeps_both_passwords(tmp_path, how):
    with_photo(tmp_path).doc.save(tmp_path / "p.pdf", encryption=how, user_pw="reader", owner_pw="boss")
    Editor(tmp_path / "p.pdf", "reader").save_smaller(tmp_path / "o.pdf", 96)
    assert [pymupdf.open(tmp_path / "o.pdf").authenticate(w) for w in ("reader", "boss", "", "x")] == [2, 4, 0, 0]


def test_smaller_scan_kept_uncompressed(tmp_path):
    """Compared with the file that was opened, not with what a normal save would make of it."""
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 1700, 2200), False)
    pix.clear_with(240)
    doc = pymupdf.open()
    doc.new_page().insert_image((0, 0, 595, 842), pixmap=pix)
    xref = doc[0].get_images()[0][0]
    doc.update_stream(xref, doc.xref_stream(xref), compress=False)
    doc.save(tmp_path / "in.pdf")
    size = (tmp_path / "in.pdf").stat().st_size
    before, after = Editor(tmp_path / "in.pdf").save_smaller(tmp_path / "o.pdf", 96)
    assert before == size > 3e6 and after < 1e5


def test_smaller_keeps_black_and_white_scans_readable(tmp_path):
    with_photo(tmp_path)
    doc = pymupdf.open(tmp_path / "in.pdf")
    page = doc.new_page()
    page.insert_image((50, 50, 350, 250), pixmap=pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 2400, 1600), False))
    xref = page.get_images()[0][0]
    doc.update_object(xref, "<</Type/XObject/Subtype/Image/Width 2400/Height 1600/BitsPerComponent 1/ColorSpace/DeviceGray>>")
    doc.update_stream(xref, (b"\xf0" * 300 + b"\x3c" * 300) * 800)
    doc.save(tmp_path / "scan.pdf")
    Editor(tmp_path / "scan.pdf").save_smaller(tmp_path / "o.pdf", 96)
    out = pymupdf.open(tmp_path / "o.pdf")
    assert out[1].get_images()[0][2] == 2400 and out[0].get_images()[0][2] == 400
    assert out[1].get_pixmap(dpi=200).samples == page.get_pixmap(dpi=200).samples


def test_smaller_never_over_the_original(tmp_path):
    ed = with_photo(tmp_path)
    with pytest.raises(PdfError, match="original"):
        ed.save_smaller(tmp_path / "in.pdf", 96)


# ----- pictures -----

@pytest.mark.parametrize("kind", ["png", "jpg"])
def test_pages_to_pictures(tmp_path, kind):
    def build(doc, page):
        hello(doc, page)
        for _ in range(8):
            doc.new_page()
    ed = start(tmp_path, build)
    folder = ed.save_pictures([0, 9], tmp_path, kind, 144)
    assert sorted(os.listdir(folder)) == [f"in-page-01.{kind}", f"in-page-10.{kind}"]
    pix = pymupdf.Pixmap(os.path.join(folder, f"in-page-01.{kind}"))
    assert (pix.width, pix.height) == (1190, 1684) and min(pix.samples) < 60
    again = ed.save_pictures([0], tmp_path, kind, 72)
    assert again != folder and len(os.listdir(folder)) == 2  # nothing is written over


def test_huge_page_to_picture(tmp_path):
    def build(doc, page):
        page.set_mediabox((0, 0, 14000, 100))
    folder = start(tmp_path, build).save_pictures([0], tmp_path, "png", 300)
    assert pymupdf.Pixmap(os.path.join(folder, os.listdir(folder)[0])).width <= 12100


def test_pictures_to_pdf(tmp_path):
    upright = photo(tmp_path / "phone.jpg", 6)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 3000, 1000), False)
    pix.clear_with(90)
    pix.save(tmp_path / "wide.png")
    pictures_to_pdf([upright, tmp_path / "wide.png"], tmp_path / "o.pdf")
    doc = Editor(tmp_path / "o.pdf").doc
    assert [(round(p.rect.width), round(p.rect.height)) for p in doc] == [(595, 842), (842, 595)]
    small, wide = (pymupdf.Rect(p.get_image_info()[0]["bbox"]) for p in doc)
    assert abs(small.width - 100) < 1 and abs(small.height - 200) < 1  # not blown up, turned upright
    assert abs(wide.width - 842) < 1 and abs(wide.height - 842 / 3) < 1
    assert doc[0].get_pixmap().pixel(297, 340)[0] > 200  # red end is up


def test_bad_picture_is_named_and_nothing_is_written(tmp_path):
    (tmp_path / "notes.jpg").write_bytes(b"not a picture")
    with pytest.raises(PdfError, match="notes.jpg"):
        pictures_to_pdf([photo(tmp_path / "ok.jpg"), tmp_path / "notes.jpg"], tmp_path / "o.pdf")
    assert not (tmp_path / "o.pdf").exists()


def test_scanner_file_with_several_pages(tmp_path):
    """A TIFF with a black and a white page, 16 by 16 dots."""
    data = b"II*\0" + (8).to_bytes(4, "little")
    for value, last in ((0, False), (255, True)):
        at = len(data)
        dots = at + 2 + 9 * 12 + 4
        data += (9).to_bytes(2, "little")
        for tag, kind, v in [(256, 3, 16), (257, 3, 16), (258, 3, 1), (259, 3, 1), (262, 3, 1), (273, 4, dots),
                             (277, 3, 1), (278, 3, 16), (279, 4, 32)]:
            data += b"".join(n.to_bytes(size, "little") for n, size in ((tag, 2), (kind, 2), (1, 4), (v, 4)))
        data += (0 if last else dots + 32).to_bytes(4, "little") + bytes([value]) * 32
    (tmp_path / "scan.tif").write_bytes(data)
    pictures_to_pdf([tmp_path / "scan.tif"], tmp_path / "o.pdf")
    doc = pymupdf.open(tmp_path / "o.pdf")
    assert [p.get_pixmap().pixel(297, 421) for p in doc] == [(0, 0, 0), (255, 255, 255)]
