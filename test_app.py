# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
import tkinter as tk

import pymupdf
import pytest

import app as window
from app import App


@pytest.fixture(scope="module")
def root():
    root = tk.Tk()  # one for all tests: Windows sometimes fails to open many in one process
    yield root
    root.destroy()


@pytest.fixture
def app(root, tmp_path, monkeypatch):
    def unexpected(title, text, **options):
        raise AssertionError(text)  # a real message would wait for a click
    monkeypatch.setattr(window.messagebox, "showwarning", unexpected)
    doc = pymupdf.open()
    page = doc.new_page()
    for x, y, text in [(72, 100, "John Smith"), (72, 200, "Work"), (400, 200, "1,250.00"),
                       (72, 230, "Total"), (400, 230, "1,250.00")]:
        page.insert_text((x, y), text)
    doc.new_page().insert_text((72, 100), "Second page")
    doc.save(tmp_path / "in.pdf")
    errors = []
    root.report_callback_exception = lambda *error: errors.append(error)  # tkinter only prints these
    app = App(root)
    app.open(str(tmp_path / "in.pdf"))
    root.update()
    yield app
    assert not errors, errors
    for child in root.winfo_children():
        child.destroy()


def click(app, text):
    target = next(t for t in app.targets if t.text == text)
    x0, y0, x1, y1 = app._to_canvas(target.rect)
    app.canvas.event_generate("<Button-1>", x=int((x0 + x1) / 2), y=int((y0 + y1) / 2))
    app.root.update()


def type_in(app, text, key="<Return>"):
    app.box.delete(0, "end")
    app.box.insert(0, text)
    app.box.focus_force()
    app.box.event_generate(key)
    app.root.update()


def page_text(app):
    return app.editor.doc[app.page].get_text()


def test_click_type_enter(app):
    click(app, "John Smith")
    type_in(app, "Priya Rao")
    assert app.box is None and "Priya Rao" in page_text(app)
    app.undo()
    assert "John Smith" in page_text(app)


def test_escape_changes_nothing(app):
    click(app, "John Smith")
    type_in(app, "Nope", "<Escape>")
    assert app.box is None and not app.editor.dirty


@pytest.mark.parametrize("agree, count", [(True, 2), (False, 1)])
def test_totals_need_a_yes(app, agree, count):
    asked = []
    app.choose = lambda changes: asked.append(changes) or (changes if agree else [])
    click(app, "1,250.00")
    type_in(app, "1,480.00")
    assert len(asked) == 1 and page_text(app).count("1,480.00") == count
    app.undo()
    assert page_text(app).count("1,250.00") == 2


def test_totals_window(app):
    def press():
        dialog = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
        dialog.focus_force()
        dialog.event_generate("<Return>")
    app.root.after(300, press)
    click(app, "1,250.00")
    type_in(app, "1,480.00")
    assert page_text(app).count("1,480.00") == 2


def test_refused_edit_keeps_what_was_typed(app, monkeypatch):
    shown = []
    monkeypatch.setattr(window.messagebox, "showwarning", lambda *a, **k: shown.append(a))
    click(app, "John Smith")
    type_in(app, "far too long " * 20)
    assert shown and app.box.get().startswith("far too long")
    app.cancel()


def test_unsaved_changes_question(app, monkeypatch, tmp_path):
    click(app, "John Smith")
    type_in(app, "Priya Rao")
    monkeypatch.setattr(window.messagebox, "askyesnocancel", lambda *a, **k: None)
    app.close()
    assert app.root.winfo_exists()
    monkeypatch.setattr(window.messagebox, "askyesnocancel", lambda *a, **k: True)
    monkeypatch.setattr(window.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / k["initialfile"]))
    assert app._ask_to_save()
    assert "Priya Rao" in pymupdf.open(tmp_path / "in-edited.pdf")[0].get_text()
    assert not app.editor.dirty


def test_add_paragraph_keyboard_and_pages(app):
    app.mode.set("add")
    app._mode_changed()
    app.canvas.event_generate("<Button-1>", x=300, y=300)
    app.root.update()
    type_in(app, "PAID")
    assert "PAID" in page_text(app)
    app.mode.set("paragraph")
    app._mode_changed()
    app._step(1)
    app._edit(app.hot)
    app.box.insert("end", " and more")
    app.turn(1)  # applies the open box first
    assert "and more" in app.editor.doc[0].get_text() and "Second page" in page_text(app)


def names(app):
    return [page.get_text().split()[0] for page in app.editor.doc]


@pytest.fixture
def many(app, tmp_path):
    doc = pymupdf.open()
    for i in range(5):
        doc.new_page().insert_text((72, 100), f"P{i} text")
    doc.save(tmp_path / "many.pdf")
    app.open(str(tmp_path / "many.pdf"))
    app.root.update()
    return app


def drag(app, start, end_row, after=False):
    t = app.pages
    t.yview_moveto(0)
    app.root.update()
    _, y, _, h = t.bbox(str(start))
    _, y2, _, h2 = t.bbox(str(end_row))
    goal = y2 + (h2 - 4 if after else 4)
    t.event_generate("<Button-1>", x=20, y=y + h // 2)
    t.event_generate("<B1-Motion>", x=20, y=y + h // 2 + 20)
    t.event_generate("<B1-Motion>", x=20, y=goal)
    t.event_generate("<ButtonRelease-1>", x=20, y=goal)
    app.root.update()


def test_page_list_follows_and_drags(many):
    app = many
    assert len(app.pages.get_children()) == 5 and 0 in app.thumbs
    drag(app, 0, 2, after=True)
    assert names(app) == ["P1", "P2", "P0", "P3", "P4"] and app.page == 2 and app._chosen() == [2]
    app.undo()
    app._select([0, 1])
    app.root.update()
    drag(app, 1, 3, after=True)  # both chosen pages move
    assert names(app) == ["P2", "P3", "P0", "P1", "P4"] and app._chosen() == [2, 3]


@pytest.mark.parametrize("below", [-15, -1, 40])
def test_dropping_at_the_bottom_edge(many, tmp_path, below):
    app = many
    app.editor.insert(str(tmp_path / "many.pdf"), 5)
    app.editor.insert(str(tmp_path / "many.pdf"), 5)
    app._refresh()
    app._select([0])
    app.root.update()
    t = app.pages
    y = t.winfo_height() + below
    t.event_generate("<Button-1>", x=20, y=40)
    t.event_generate("<B1-Motion>", x=20, y=80)
    t.event_generate("<B1-Motion>", x=20, y=y)
    app.root.update()
    lowest = max(int(r) for r in t.get_children() if t.bbox(r))
    t.event_generate("<ButtonRelease-1>", x=20, y=y)
    app.root.update()
    assert 0 < app.page <= lowest + 1 < 14  # lands by the pages in view, not at the end of the document


def test_clicking_a_page_opens_it(many):
    app = many
    app.pages.yview_moveto(0)
    app.root.update()
    _, y, _, h = app.pages.bbox("1")
    app.pages.event_generate("<Button-1>", x=20, y=y + h // 2)
    app.pages.event_generate("<ButtonRelease-1>", x=20, y=y + h // 2)
    app.root.update()
    assert app.page == 1 and any("P1" in t.text for t in app.targets) and not app.editor.dirty


def test_shift_rotate_delete(many, monkeypatch):
    app = many
    app._select([1])
    app.root.update()
    app.shift_pages(1)
    assert names(app) == ["P0", "P2", "P1", "P3", "P4"] and app.page == 2
    app.shift_pages(-1)
    app.shift_pages(-1)
    app.shift_pages(-1)  # already first
    assert names(app)[0] == "P1" and app.page == 0
    app.rotate_pages()
    assert app.editor.doc[0].rect.width > app.editor.doc[0].rect.height
    app._select([3, 4])
    app.root.update()
    app.delete_pages()
    assert len(app.pages.get_children()) == 3 and app.page == 2
    shown = []
    monkeypatch.setattr(window.messagebox, "showwarning", lambda *a, **k: shown.append(a))
    app._select([0, 1, 2])
    app.root.update()
    app.delete_pages()
    assert shown and app.editor.doc.page_count == 3


def test_add_locked_pdf_then_undo(many, monkeypatch, tmp_path):
    app = many
    doc = pymupdf.open()
    for i in range(2):
        doc.new_page().insert_text((72, 100), f"L{i}")
    doc.save(tmp_path / "locked.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    answers = ["nope", "pw"]
    monkeypatch.setattr(window.filedialog, "askopenfilename", lambda **k: str(tmp_path / "locked.pdf"))
    monkeypatch.setattr(window.simpledialog, "askstring", lambda *a, **k: answers.pop(0))
    app._select([4])
    app.root.update()
    app.add_pdf()
    app.root.update()
    assert names(app)[5:] == ["L0", "L1"] and app._chosen() == [5, 6] and app.page == 5 and not answers
    app.undo()
    app.root.update()
    assert app.page == 4 and len(app.pages.get_children()) == 5
    monkeypatch.setattr(window.simpledialog, "askstring", lambda *a, **k: None)
    app.add_pdf()
    assert app.editor.doc.page_count == 5
    app.open(str(tmp_path / "locked.pdf"))  # giving up on the password keeps the open file
    assert app.editor.doc.page_count == 5


def test_extract(many, monkeypatch, tmp_path):
    monkeypatch.setattr(window.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / k["initialfile"]))
    many._select([1, 3])
    many.root.update()
    many.extract_pages()
    assert [p.get_text().split()[0] for p in pymupdf.open(tmp_path / "many-pages.pdf")] == ["P1", "P3"]


def test_open_typing_box_is_applied_before_page_changes(many):
    app = many
    app._edit(app.targets[0])
    app.box.delete(0, "end")
    app.box.insert(0, "Edited")
    app.pages.selection_set("2")
    app.root.update()
    assert app.page == 2 and names(app)[0] == "Edited"


def test_buttons_use_the_open_page_when_none_is_chosen(many):
    many.pages.selection_set()
    many.root.update()
    many.delete_pages()
    assert names(many) == ["P1", "P2", "P3", "P4"]


def pull(app, start, end):
    """Points are in page units."""
    (x0, y0, x1, y1) = (int(v) for v in app._to_canvas((*start, *end)))
    app.canvas.event_generate("<Button-1>", x=x0, y=y0)
    app.canvas.event_generate("<B1-Motion>", x=(x0 + x1) // 2, y=(y0 + y1) // 2, state=0x100)
    app.canvas.event_generate("<B1-Motion>", x=x1, y=y1, state=0x100)
    app.canvas.event_generate("<ButtonRelease-1>", x=x1, y=y1, state=0x100)
    app.root.update()


def use(app, mode):
    app.buttons[mode].invoke()
    app.root.update()


def test_drag_to_highlight_and_click_to_remove(app):
    use(app, "highlight")
    pull(app, (74, 97), (120, 97))
    assert len(app.targets) == 1 and not app.canvas.find_withtag("pull")
    pull(app, (90, 97), (90, 97))
    assert app.targets == []


def test_comment_add_change_delete(app):
    use(app, "comment")
    pull(app, (300, 300), (300, 300))
    app.box.insert("1.0", "Please check")
    app.box.focus_force()
    app.box.event_generate("<Control-Return>")
    app.root.update()
    assert [t.text for t in app.targets] == ["Please check"]
    for text, left in (("Checked", ["Checked"]), ("", [])):
        pull(app, (305, 305), (305, 305))
        app.box.delete("1.0", "end")
        app.box.insert("1.0", text)
        assert app.finish()
        app.root.update()
        assert [t.text for t in app.targets] == left


def test_picture_by_pull(app, tmp_path, monkeypatch):
    pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 20), False).save(tmp_path / "p.png")
    monkeypatch.setattr(window.filedialog, "askopenfilename", lambda **k: str(tmp_path / "p.png"))
    use(app, "picture")
    pull(app, (400, 400), (300, 350))  # dragged backwards
    box, = app.editor.doc[0].get_image_info()
    assert box["bbox"][0] >= 298 and box["bbox"][2] <= 402
    monkeypatch.setattr(window.filedialog, "askopenfilename", lambda **k: "")
    pull(app, (100, 400), (200, 450))
    assert len(app.editor.doc[0].get_image_info()) == 1


def test_black_out_by_pull(app, monkeypatch):
    warned = []
    monkeypatch.setattr(window.messagebox, "showwarning", lambda *a, **k: warned.append(a[1]))
    use(app, "black")
    pull(app, (100, 95), (101, 96))  # a slip of the hand does nothing
    assert not app.editor.dirty
    pull(app, (60, 88), (200, 106))
    assert "John" not in page_text(app) and "Work" in page_text(app) and warned == []
    pull(app, (390, 188), (500, 206))
    assert page_text(app).count("1,250.00") == 1 and "page 1" in warned[0]
