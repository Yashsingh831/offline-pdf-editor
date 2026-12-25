# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""The PDF Editor window."""
import contextlib
import ctypes
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import pymupdf

import totals
from editor import Editor, Field, Paragraph, PdfError

MARGIN = 12
HINTS = {
    "edit": "Click any text to change it. Enter applies, Esc cancels.",
    "paragraph": "Click a paragraph to rewrite it. Ctrl+Enter applies, Esc cancels.",
    "add": "Click an empty spot to add text there. Enter applies, Esc cancels.",
}


class App:
    def __init__(self, root):
        self.root = root
        self.editor = None
        self.page = 0
        self.scale = root.winfo_fpixels("1i") / 72  # screen dots per page unit at 100%
        self.zoom = 1.0
        self.targets = []
        self.hot = None  # the target under the pointer or chosen with the arrow keys
        self.box = None  # the open typing box
        self.commit = None  # applies what is in the box
        self.mode = tk.StringVar(value="edit")
        self.status = tk.StringVar(value="Open a PDF to start.")
        self._build()
        self._refresh()

    # ----- layout -----

    def _build(self):
        root = self.root
        root.title("PDF Editor")
        root.geometry(f"{min(1100, root.winfo_screenwidth() - 80)}x{min(850, root.winfo_screenheight() - 120)}")
        bar = ttk.Frame(root, padding=6)
        bar.pack(fill="x")
        self.buttons = {}

        def button(name, text, command, width=None):
            self.buttons[name] = ttk.Button(bar, text=text, command=command, width=width)
            self.buttons[name].pack(side="left", padx=2)

        def gap():
            ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)

        button("open", "Open", self.open)
        button("undo", "Undo", self.undo)
        button("save", "Save copy", self.save)
        gap()
        for value, text in [("edit", "Edit text"), ("paragraph", "Paragraph"), ("add", "Add text")]:
            self.buttons[value] = ttk.Radiobutton(
                bar, text=text, value=value, variable=self.mode, command=self._mode_changed, style="Toolbutton")
            self.buttons[value].pack(side="left", padx=2)
        button("scan", "Read this scan", self.read_scan)
        gap()
        button("back", "<", lambda: self.turn(-1), 3)
        self.place = ttk.Label(bar, width=10, anchor="center")
        self.place.pack(side="left")
        button("next", ">", lambda: self.turn(1), 3)
        gap()
        button("out", "-", lambda: self.set_zoom(self.zoom / 1.2), 3)
        self.percent = ttk.Label(bar, width=6, anchor="center")
        self.percent.pack(side="left")
        button("in", "+", lambda: self.set_zoom(self.zoom * 1.2), 3)

        ttk.Label(root, textvariable=self.status, padding=(8, 4), relief="sunken").pack(side="bottom", fill="x")
        middle = ttk.Frame(root)
        middle.pack(fill="both", expand=True)
        self.canvas = c = tk.Canvas(middle, background="#8a8f98", highlightthickness=0, takefocus=True)
        down = ttk.Scrollbar(middle, orient="vertical", command=c.yview)
        across = ttk.Scrollbar(middle, orient="horizontal", command=c.xview)
        c.configure(yscrollcommand=down.set, xscrollcommand=across.set)
        down.pack(side="right", fill="y")
        across.pack(side="bottom", fill="x")
        c.pack(fill="both", expand=True)

        c.bind("<Motion>", self._hover)
        c.bind("<Button-1>", self._click)
        c.bind("<MouseWheel>", lambda e: c.yview_scroll(-e.delta // 120 * 2, "units"))
        c.bind("<Shift-MouseWheel>", lambda e: c.xview_scroll(-e.delta // 120 * 2, "units"))
        c.bind("<Control-MouseWheel>", lambda e: self.set_zoom(self.zoom * (1.1 if e.delta > 0 else 1 / 1.1)))
        c.bind("<Down>", lambda e: self._step(1))
        c.bind("<Up>", lambda e: self._step(-1))
        c.bind("<Return>", lambda e: self.hot is not None and self._edit(self.hot))
        c.bind("<Next>", lambda e: self.turn(1))
        c.bind("<Prior>", lambda e: self.turn(-1))
        root.bind("<Control-o>", lambda e: self.open())
        root.bind("<Control-s>", lambda e: self.save())
        root.bind("<Control-z>", lambda e: None if self.box else self.undo())
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _refresh(self):
        """Redraw the page and find what can be clicked."""
        has = self.editor is not None
        for name, widget in self.buttons.items():
            widget.state(["!disabled" if has or name == "open" else "disabled"])
        self.canvas.delete("all")
        self.hot, self.targets = None, []
        if not has:
            return
        pages = self.editor.doc.page_count
        self.buttons["undo"].state(["!disabled" if self.editor.history else "disabled"])
        self.buttons["back"].state(["!disabled" if self.page else "disabled"])
        self.buttons["next"].state(["!disabled" if self.page < pages - 1 else "disabled"])
        page = self.editor.doc[self.page]
        self.buttons["scan"].state(["!disabled" if page.get_images() else "disabled"])
        self.place["text"] = f"{self.page + 1} of {pages}"
        self.percent["text"] = f"{self.zoom * 100:.0f}%"
        dots = self.zoom * self.scale
        self.image = tk.PhotoImage(data=self.editor.render(self.page, dots))
        self.canvas.create_image(MARGIN, MARGIN, image=self.image, anchor="nw")
        self.canvas["scrollregion"] = (0, 0, self.image.width() + 2 * MARGIN, self.image.height() + 2 * MARGIN)
        if self.mode.get() == "edit":
            self.targets = self.editor.fields(self.page) + self.editor.units(self.page)
        elif self.mode.get() == "paragraph":
            self.targets = self.editor.paragraphs(self.page)
        star = "*" if self.editor.dirty else ""
        self.root.title(f"{star}{os.path.basename(self.editor.path)} - PDF Editor")

    def _hint(self):
        if self.editor and self.mode.get() != "add" and not self.targets:
            if self.editor.doc[self.page].get_images():
                self.status.set("This page looks like a scan. Press \"Read this scan\", then use Edit text.")
            else:
                self.status.set("There is nothing to edit here in this mode.")
        else:
            self.status.set(HINTS[self.mode.get()])

    def _mode_changed(self):
        if self.finish():
            self._refresh()
            self._hint()

    # ----- positions -----

    def _to_page(self, event):
        dots = self.zoom * self.scale
        return pymupdf.Point(
            (self.canvas.canvasx(event.x) - MARGIN) / dots, (self.canvas.canvasy(event.y) - MARGIN) / dots)

    def _to_canvas(self, rect):
        dots = self.zoom * self.scale
        return tuple(v * dots + MARGIN for v in rect)

    def _at(self, point):
        inside = [t for t in self.targets if point in t.rect]
        # Boxes of tight lines overlap, so take the one whose middle is nearest.
        return min(inside, default=None, key=lambda t: abs((t.rect.y0 + t.rect.y1) / 2 - point.y))

    def _highlight(self, target):
        self.hot = target
        self.canvas.delete("hot")
        if target is not None:
            self.canvas.create_rectangle(*self._to_canvas(target.rect), outline="#0067c0", width=2, tags="hot")

    def _hover(self, event):
        if self.box or not self.editor:
            return
        target = self._at(self._to_page(event))
        if target is not self.hot:
            self._highlight(target)
        self.canvas["cursor"] = "crosshair" if self.mode.get() == "add" else "hand2" if target else ""

    def _step(self, by):
        if self.box or not self.targets:
            return
        order = sorted(self.targets, key=lambda t: (round(t.rect.y0), t.rect.x0))
        at = next((i for i, t in enumerate(order) if t is self.hot), -1 if by > 0 else 0)
        self._highlight(order[(at + by) % len(order)])
        top = self._to_canvas(self.hot.rect)[1]
        height = self.image.height() + 2 * MARGIN
        view = self.canvas.yview()
        if not view[0] < top / height < view[1] - 0.05:
            self.canvas.yview_moveto(max(0, top / height - 0.2))

    # ----- editing -----

    def _click(self, event):
        self.canvas.focus_set()
        if not self.editor:
            return
        if self.box:
            self.finish()
            return
        point = self._to_page(event)
        if self.mode.get() == "add":
            if point in self.editor.doc[self.page].rect:
                self._type_box(pymupdf.Rect(point.x, point.y - 7, point.x + 150, point.y + 7), "", 11,
                               lambda text: self.editor.add_text(self.page, point, text))
            return
        target = self._at(point)
        if target is not None:
            self._edit(target)

    def _edit(self, target):
        if isinstance(target, Paragraph):
            self._type_box(target.rect, target.text, target.units[0].size,
                           lambda text: self.editor.rewrite(self.page, target, text), many=True)
        elif isinstance(target, Field):
            def put(value):
                self.editor.set_field(self.page, target.xref, value)
                return ""
            if target.kind == "check":
                self._apply(lambda: put(not target.value))
            else:
                self._type_box(target.rect, target.value, 11, put, choices=target.choices)
        else:
            self._type_box(target.rect, target.text, target.size, lambda text: self._replace(target, text))

    def _replace(self, unit, text):
        text = " ".join(text.split())
        units = self.editor.units(self.page)
        index = next(i for i, u in enumerate(units) if u.rect == unit.rect and u.text == unit.text)
        found, unsure = totals.suggest(units, index, text)
        changes = [(units[i], new) for i, new in found]
        if changes:
            changes = self.choose(changes)
        note = self.editor.replace(self.page, [(unit, text)] + changes)
        if unsure:
            names = ", ".join(units[i].text for i in unsure)
            note += f" Check these yourself, I could not tell how they were worked out: {names}."
        return note

    def choose(self, changes):
        """Ask which follow-on totals to update."""
        window = tk.Toplevel(self.root)
        window.title("Update totals?")
        window.transient(self.root)
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=16)
        frame.pack()
        ttk.Label(frame, text="These numbers depend on the one you changed.\nTick the ones to update.").pack(anchor="w")
        ticks = []
        for unit, new in changes:
            ticks.append(tk.BooleanVar(window, value=True))
            ttk.Checkbutton(frame, text=f"{unit.text}   \u2192   {new}", variable=ticks[-1]).pack(anchor="w", pady=2)
        picked = []

        def update():
            picked.extend(c for c, tick in zip(changes, ticks) if tick.get())
            window.destroy()

        row = ttk.Frame(frame)
        row.pack(anchor="e", pady=(12, 0))
        yes = ttk.Button(row, text="Update ticked", command=update)
        yes.pack(side="left", padx=4)
        ttk.Button(row, text="Leave them", command=window.destroy).pack(side="left")
        window.bind("<Return>", lambda e: update())
        window.bind("<Escape>", lambda e: window.destroy())
        window.geometry(f"+{self.root.winfo_rootx() + 200}+{self.root.winfo_rooty() + 150}")
        yes.focus_set()
        window.grab_set()
        window.wait_window()
        return picked

    def _type_box(self, rect, text, size, action, many=False, choices=None):
        """Open a typing box over rect; action(text) applies it and returns a note."""
        self._highlight(None)
        x0, y0, x1, y1 = self._to_canvas(rect)
        font = ("Segoe UI", -max(12, round(size * self.zoom * self.scale)))
        width = max(x1 - x0 + 40, 160)
        if many:
            box = tk.Text(self.canvas, font=font, wrap="word", undo=True, relief="solid", borderwidth=1)
            box.insert("1.0", text)
            box.bind("<Control-Return>", lambda e: (self.finish(), "break")[1])
            height = max(y1 - y0 + 60, 100)
            read = lambda: box.get("1.0", "end-1c")
        else:
            if choices:
                box = ttk.Combobox(self.canvas, font=font, values=choices)
                box.set(text)
            else:
                box = tk.Entry(self.canvas, font=font, relief="solid", borderwidth=1)
                box.insert(0, text)
            box.select_range(0, "end")
            box.bind("<Return>", lambda e: self.finish())
            height = max(y1 - y0 + 6, 26)
            read = box.get
        box.bind("<Escape>", lambda e: self.cancel())
        self.canvas.create_window(x0 - 3, y0 - 3, window=box, anchor="nw", width=width, height=height, tags="box")
        self.box = box
        self.commit = lambda: None if read() == text else self._apply(lambda: action(read()))
        box.focus_set()

    def _apply(self, action):
        """Run a change. Returns False, leaving the typing box open, if it was refused."""
        try:
            note = action()
        except PdfError as e:
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            return False
        self._refresh()
        self.status.set(note.strip() or "Done. Press Undo to go back, or Save copy when you are finished.")
        return True

    def finish(self):
        """Apply an open typing box. Returns False if that failed."""
        if self.box:
            commit, self.commit = self.commit, lambda: False  # Enter pressed twice must not apply twice
            if commit() is False:
                self.commit = commit
                self.box.focus_set()
                return False
            self.cancel()
        return True

    def cancel(self):
        if self.box:
            self.box.destroy()
            self.canvas.delete("box")
            self.box = self.commit = None
            self.canvas.focus_set()

    # ----- buttons -----

    def open(self, path=None):
        if not self.finish() or not self._ask_to_save():
            return
        path = path or filedialog.askopenfilename(parent=self.root, filetypes=[("PDF files", "*.pdf")])
        if not path:
            return
        try:
            editor = Editor(path)
        except PdfError as e:
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            return
        self.editor, self.page = editor, 0
        self.root.update_idletasks()
        room = self.canvas.winfo_width() - 2 * MARGIN
        self.zoom = min(1.5, max(0.5, room / (editor.doc[0].rect.width * self.scale)))
        self._refresh()
        self.canvas.yview_moveto(0)
        self._hint()
        self.canvas.focus_set()
        if editor.signed:
            messagebox.showwarning("PDF Editor", "This PDF is digitally signed. Changing it will make the signature "
                                   "invalid in the copy you save.", parent=self.root)

    def save(self):
        """Returns True if a copy was saved."""
        if not self.editor or not self.finish():
            return False
        folder, name = os.path.split(os.path.abspath(self.editor.path))
        path = filedialog.asksaveasfilename(
            parent=self.root, initialdir=folder, initialfile=os.path.splitext(name)[0] + "-edited.pdf",
            defaultextension=".pdf", filetypes=[("PDF files", "*.pdf")])
        if not path:
            return False
        try:
            self.editor.save(path)
        except PdfError as e:
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            return False
        self._refresh()
        self.status.set(f"Saved as {path}")
        return True

    def undo(self):
        self.cancel()
        if self.editor and self.editor.undo():
            self._refresh()
            self.status.set("Undone.")

    def turn(self, by):
        if self.editor and self.finish() and 0 <= self.page + by < self.editor.doc.page_count:
            self.page += by
            self._refresh()
            self.canvas.yview_moveto(0)
            self._hint()

    def set_zoom(self, zoom):
        if self.editor and self.finish():
            self.zoom = min(4, max(0.25, zoom))
            self._refresh()

    def read_scan(self):
        if not self.finish():
            return
        self.status.set("Reading the page...")
        self.root["cursor"] = "watch"
        self.root.update_idletasks()
        try:
            count = self.editor.read_scan(self.page)
        except PdfError as e:
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            count = 0
        finally:
            self.root["cursor"] = ""
        self.mode.set("edit")
        self._refresh()
        self.status.set(f"Found {count} pieces of text. Click one to change it. Edits on a scan are approximate."
                        if count else "No readable text was found in the picture on this page.")

    def _ask_to_save(self):
        """Returns False if the user wants to stay."""
        if not self.editor or not self.editor.dirty:
            return True
        answer = messagebox.askyesnocancel("PDF Editor", "Save a copy with your changes first?", parent=self.root)
        return self.save() if answer else answer is False

    def close(self):
        if self.finish() and self._ask_to_save():
            self.root.destroy()


def selftest(folder):
    """Check a packaged build: edit an invoice and read a scan. Writes selftest.txt."""
    lines = []
    try:
        source, copy = os.path.join(folder, "sample.pdf"), os.path.join(folder, "sample-edited.pdf")
        doc = pymupdf.open()
        page = doc.new_page()
        for x, y, text in [(72, 100, "John Smith"), (72, 200, "Work"), (400, 200, "1,250.00"),
                           (72, 230, "Total"), (400, 230, "1,250.00")]:
            page.insert_text((x, y), text)
        doc.save(source)
        root = tk.Tk()
        app = App(root)
        app.choose = lambda changes: changes
        app.open(source)
        for old, new in [("John Smith", "Priya Rao"), ("1,250.00", "1,480.00")]:
            app._edit(next(t for t in app.targets if t.text == old))
            app.box.delete(0, "end")
            app.box.insert(0, new)
            assert app.finish()
        app.editor.save(copy)
        root.destroy()
        text = pymupdf.open(copy)[0].get_text()
        assert "Priya Rao" in text and "John" not in text and text.count("1,480.00") == 2 and "1,250" not in text
        lines.append("edit ok")
        picture = page.get_pixmap(dpi=200)
        flat = pymupdf.open()
        flat.new_page().insert_image(page.rect, pixmap=picture)
        flat.save(source)
        reader = Editor(source)
        assert reader.read_scan(0) and any("Smith" in u.text for u in reader.units(0))
        lines.append("scan ok")
    except Exception as e:
        lines.append(f"FAILED {type(e).__name__}: {e}")
    with open(os.path.join(folder, "selftest.txt"), "w") as f:
        f.write("\n".join(lines))
    return 0 if lines[-1] == "scan ok" else 1


def main():
    if sys.argv[1:2] == ["--selftest"]:
        sys.exit(selftest(sys.argv[2]))
    with contextlib.suppress(Exception):
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled screens
    root = tk.Tk()
    app = App(root)
    if len(sys.argv) > 1:
        root.after(100, lambda: app.open(sys.argv[1]))
    root.mainloop()


if __name__ == "__main__":
    main()
