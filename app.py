# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""The PDF Editor window."""
import contextlib
import ctypes
import os
import re
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import pymupdf

import convert

import totals
from editor import (DRAWINGS, Editor, Field, Mark, NeedsPassword, Paragraph, PdfError, Picture,
                    pictures_to_pdf)

MARGIN = 12
HINTS = {
    "edit": "Click any text to change it. Enter applies, Esc cancels.",
    "paragraph": "Click a paragraph to rewrite it. Ctrl+Enter applies, Esc cancels.",
    "add": "Click an empty spot to add text there. Enter applies, Esc cancels.",
    "highlight": "Drag across text to highlight it. Click a highlight to remove it.",
    "comment": "Click where the comment belongs, or click a comment to change it. Ctrl+Enter applies, empty deletes.",
    "picture": "Click to place a picture or an image of your signature, or drag a box for its size.",
    "draw": "Choose a shape and colour, then drag on the page. Click a drawing to remove it.",
    "move": "Drag a picture to move it, or its corner square to resize it. Double-click replaces it, Delete removes it.",
    "black": "Drag a box over private details. What is under it is removed from your copy, not just covered.",
}
DRAGGED = ("highlight", "picture", "black", "draw")
COLOURS = {"Red": (0.85, 0.1, 0.1), "Blue": (0.1, 0.3, 0.85), "Green": (0.1, 0.55, 0.2), "Black": (0, 0, 0),
           "Grey": (0.5, 0.5, 0.5)}
PICTURES = [("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff"), ("All files", "*.*")]
NUMBERS = {"1": "{n}", "Page 1": "Page {n}", "Page 1 of 9": "Page {n} of {all}"}
SMALLER = {"Good (150 dots per inch)": 150, "Smallest (96 dots per inch)": 96}
DETAIL = {"Screen (96 dots per inch)": 96, "Good (150 dots per inch)": 150, "Print (300 dots per inch)": 300}
GRIP = 7  # half the size of the square that resizes a picture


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
        self.thumbs = {}  # page number: its small picture in the page list
        self.drag = None  # (where the press began, are pages being dragged)
        self.start = None  # where a drag on the page began
        self.path = []  # the points of a pen drawing
        self.resizing = False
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

        tools = ttk.Frame(root, padding=(6, 0, 6, 6))
        tools.pack(fill="x")

        def button(name, text, command, width=None, bar=bar):
            self.buttons[name] = ttk.Button(bar, text=text, command=command, width=width)
            self.buttons[name].pack(side="left", padx=2)

        def gap(bar=bar):
            ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)

        button("open", "Open", self.open)
        button("undo", "Undo", self.undo)
        button("save", "Save copy", self.save)
        gap()
        for tool in [("edit", "Edit text"), ("paragraph", "Paragraph"), ("add", "Add text"), None,
                            ("highlight", "Highlight"), ("comment", "Comment"), ("black", "Black out"), None,
                            ("picture", "Add picture"), ("move", "Move picture"), None, ("draw", "Draw")]:
            if tool is None:
                gap(tools)
                continue
            value, text = tool
            self.buttons[value] = ttk.Radiobutton(
                tools, text=text, value=value, variable=self.mode, command=self._mode_changed, style="Toolbutton")
            self.buttons[value].pack(side="left", padx=2)
        self.shape, self.colour = tk.StringVar(value="Pen"), tk.StringVar(value="Red")
        for name, var, values in [("shape", self.shape, ["Pen", "Line", "Arrow", "Box", "Circle"]),
                                  ("colour", self.colour, list(COLOURS))]:
            self.buttons[name] = box = ttk.Combobox(tools, textvariable=var, values=values, width=6, state="readonly")
            box.pack(side="left", padx=2)
            box.bind("<<ComboboxSelected>>", lambda e: self.buttons["draw"].invoke())
        gap(tools)
        button("scan", "Read this scan", self.read_scan, bar=tools)
        button("back", "<", lambda: self.turn(-1), 3)
        self.place = ttk.Label(bar, width=10, anchor="center")
        self.place.pack(side="left")
        button("next", ">", lambda: self.turn(1), 3)
        gap()
        button("out", "-", lambda: self.set_zoom(self.zoom / 1.2), 3)
        self.percent = ttk.Label(bar, width=6, anchor="center")
        self.percent.pack(side="left")
        button("in", "+", lambda: self.set_zoom(self.zoom * 1.2), 3)
        gap()
        self.menu = menu = tk.Menu(root, tearoff=False, postcommand=self._update_menu)
        for item in [("Set password...", self.set_password), ("Remove password...", self.remove_password),
                     None, ("Save as Word...", lambda: self.save_office("Word", ".docx")),
                     ("Save as Excel...", lambda: self.save_office("Excel", ".xlsx")),
                     ("Make scans searchable", self.make_searchable),
                     None, ("Save smaller copy...", self.save_smaller),
                     ("Save pages as pictures...", self.save_pictures), None,
                     ("Make a PDF from pictures...", self.from_pictures)]:
            if item:
                menu.add_command(label=item[0], command=item[1])
            else:
                menu.add_separator()
        self.convert = ttk.Menubutton(bar, text="Convert and protect", menu=menu)
        self.convert.pack(side="left", padx=2)

        ttk.Label(root, textvariable=self.status, padding=(8, 4), relief="sunken").pack(side="bottom", fill="x")
        self._build_pages(root)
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
        c.bind("<B1-Motion>", self._pull)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<MouseWheel>", lambda e: c.yview_scroll(-e.delta // 120 * 2, "units"))
        c.bind("<Shift-MouseWheel>", lambda e: c.xview_scroll(-e.delta // 120 * 2, "units"))
        c.bind("<Control-MouseWheel>", lambda e: self.set_zoom(self.zoom * (1.1 if e.delta > 0 else 1 / 1.1)))
        c.bind("<Double-Button-1>", lambda e: self._replace_picture() if self.mode.get() == "move" else self._click(e))
        c.bind("<Delete>", self._delete_picture)
        c.bind("<Down>", lambda e: self._step(1))
        c.bind("<Up>", lambda e: self._step(-1))
        c.bind("<Return>", lambda e: self.hot is not None and self._edit(self.hot))
        c.bind("<Next>", lambda e: self.turn(1))
        c.bind("<Prior>", lambda e: self.turn(-1))
        root.bind("<Control-o>", lambda e: self.open())
        root.bind("<Control-s>", lambda e: self.save())
        root.bind("<Control-z>", lambda e: None if self.box else self.undo())
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _build_pages(self, root):
        side = ttk.Frame(root, padding=(6, 0, 0, 6))
        side.pack(side="left", fill="y")
        tools = ttk.Frame(side)
        tools.pack(side="bottom", fill="x", pady=(6, 0))
        for i, (name, text, command) in enumerate([
            ("add_pdf", "Add PDF", self.add_pdf), ("rotate", "Rotate", self.rotate_pages),
            ("delete", "Delete", self.delete_pages), ("extract", "Extract", self.extract_pages),
            ("watermark", "Watermark", self.add_watermark), ("number", "Page numbers", self.add_numbers)]):
            self.buttons[name] = ttk.Button(tools, text=text, command=command)
            self.buttons[name].grid(row=i // 2, column=i % 2, sticky="ew", padx=1, pady=1)
        tools.columnconfigure((0, 1), weight=1)

        self.thumb = round(110 * self.scale / (96 / 72))
        ttk.Style(root).configure("Pages.Treeview", rowheight=self.thumb + 12)
        self.pages = t = ttk.Treeview(side, show="tree", selectmode="extended", style="Pages.Treeview")
        t.column("#0", width=self.thumb + 70, stretch=False)
        bar = ttk.Scrollbar(side, orient="vertical", command=t.yview)

        def scrolled(*where):
            bar.set(*where)
            self.root.after_idle(self._draw_thumbs)

        t.configure(yscrollcommand=scrolled)
        bar.pack(side="right", fill="y")
        t.pack(side="left", fill="y", expand=True)
        self.marker = tk.Frame(t, background="#0067c0", height=3)  # shows where dragged pages will land
        t.bind("<<TreeviewSelect>>", self._page_chosen)
        t.bind("<Button-1>", self._drag_start)
        t.bind("<B1-Motion>", self._drag_move)
        t.bind("<ButtonRelease-1>", self._drag_end)
        t.bind("<Delete>", lambda e: self.delete_pages())
        t.bind("<Alt-Up>", lambda e: (self.shift_pages(-1), "break")[1])
        t.bind("<Alt-Down>", lambda e: (self.shift_pages(1), "break")[1])

    # ----- page list -----

    def _list_pages(self):
        """Match the page list to the document and mark the open page."""
        count = self.editor.doc.page_count if self.editor else 0
        rows = self.pages.get_children()
        for i in range(len(rows), count):
            self.pages.insert("", "end", iid=str(i), text=f" {i + 1}")
        if len(rows) > count:
            self.pages.delete(*rows[count:])
        if count and str(self.page) not in self.pages.selection():
            self._select([self.page])
        self.root.after_idle(self._draw_thumbs)

    def _draw_thumbs(self):
        """Draw the small pictures that are on screen and not drawn yet."""
        if not self.editor or not self.pages.winfo_exists():
            return
        for row in self.pages.get_children():
            number = int(row)
            if number not in self.thumbs and self.pages.bbox(row):
                size = self.editor.doc[number].rect
                zoom = self.thumb / max(size.width, size.height)
                self.thumbs[number] = image = tk.PhotoImage(data=self.editor.render(number, zoom))
                w, h = image.width(), image.height()
                for edge in [(0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)]:
                    image.put("#9aa0a8", to=edge)  # white pages need an outline on a white list
                self.pages.item(row, image=self.thumbs[number])

    def _chosen(self):
        return sorted(int(row) for row in self.pages.selection()) or [self.page]

    def _select(self, numbers):
        rows = [str(n) for n in numbers]
        self.pages.selection_set(rows)
        self.pages.focus(rows[0])
        self.pages.see(rows[0])

    def _page_chosen(self, event=None):
        chosen = self._chosen()
        if not self.editor or not chosen or self.page in chosen:
            return
        if self.finish():
            self.show(chosen[0])
        else:
            self._select([self.page])

    def _drag_start(self, event):
        row = self.pages.identify_row(event.y)
        self.drag = None
        if row and not event.state & 0x5:  # Shift and Ctrl choose several pages instead
            self.drag = (event.y, False)
            if row in self.pages.selection():
                self.pages.focus_set()
                return "break"  # keep all chosen pages chosen while they are dragged

    def _drop_place(self, y):
        """The page number that dragged pages would land in front of."""
        y = min(max(1, y), self.pages.winfo_height() - 2)  # the pointer can leave the list while dragging
        row = self.pages.identify_row(y)
        if not row:
            return len(self.pages.get_children())
        box = self.pages.bbox(row)  # empty for a row that only just shows
        return int(row) + bool(box and y > box[1] + box[3] / 2)

    def _drag_move(self, event):
        if not self.drag:
            return
        if not self.drag[1] and abs(event.y - self.drag[0]) < 8:
            return "break"
        self.drag = (self.drag[0], True)
        if event.y < 20 or event.y > self.pages.winfo_height() - 20:
            self.pages.yview_scroll(-1 if event.y < 20 else 1, "units")
        place = self._drop_place(event.y)
        rows = self.pages.get_children()
        box = self.pages.bbox(rows[min(place, len(rows) - 1)])
        if box:
            self.marker.place(x=0, y=box[1] + (box[3] if place == len(rows) else 0) - 1, relwidth=1)
        return "break"

    def _drag_end(self, event):
        drag, self.drag = self.drag, None
        self.marker.place_forget()
        if not drag:
            return
        if drag[1]:
            self.move_pages(self._drop_place(event.y))
        elif self.pages.identify_row(event.y):
            self.pages.selection_set(self.pages.identify_row(event.y))

    def _change_pages(self, action, status):
        """Run a change to the page list. action returns the pages to choose afterwards, and a note."""
        if not self.editor or not self.finish():
            return
        try:
            chosen, note = action()
        except PdfError as e:
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            return
        self.page = chosen[0]
        self.thumbs.clear()
        self._refresh()
        self._select(chosen)
        self.canvas.yview_moveto(0)
        self.status.set(note or status)

    def move_pages(self, place):
        moving = self._chosen()
        count = len(self.pages.get_children())
        rest = [i for i in range(count) if i not in moving]
        at = sum(i < place for i in rest)
        order = rest[:at] + moving + rest[at:]
        if order != list(range(count)):
            self._change_pages(lambda: (self.editor.arrange(order), (list(range(at, at + len(moving))), ""))[1],
                               "Moved. Press Undo to go back.")

    def shift_pages(self, by):
        chosen = self._chosen()
        if self.editor:
            self.move_pages(max(0, chosen[0] - 1) if by < 0 else chosen[-1] + 2)

    def rotate_pages(self):
        chosen = self._chosen()
        self._change_pages(lambda: (self.editor.rotate(chosen), (chosen, ""))[1], "Turned. Press Undo to go back.")

    def delete_pages(self):
        chosen = self._chosen()
        rest = [i for i in range(len(self.pages.get_children())) if i not in chosen]
        self._change_pages(
            lambda: (self.editor.arrange(rest), ([min(chosen[0], len(rest) - 1)], ""))[1],
            f"Deleted {len(chosen)} page{'s' * (len(chosen) > 1)}. Press Undo to bring back.")

    def add_pdf(self):
        if not self.editor or not self.finish():
            return
        path = filedialog.askopenfilename(parent=self.root, title="Add the pages of", filetypes=[("PDF files", "*.pdf")])
        if not path:
            return
        at = self._chosen()[-1] + 1

        def add():
            result = self._with_password(path, lambda password: self.editor.insert(path, at, password))
            if result is None:
                return [self.page], "Nothing was added."
            return list(range(at, at + result[0])), result[1]

        self._change_pages(add, "Added after the page you had chosen. Drag pages to move them.")

    def add_watermark(self):
        if not self.editor or not self.finish():
            return
        answer = self._form("Watermark", [("Words", "DRAFT", None), ("Colour", "Grey", list(COLOURS))], "Add to every page")
        if answer:
            words, colour = answer
            self._change_pages(lambda: (self.editor.watermark(words, COLOURS[colour]), ([self.page], ""))[1],
                               "Added to every page. Press Undo to go back.")

    def add_numbers(self):
        if not self.editor or not self.finish():
            return
        places = [f"{a} {b}" for a in ("Bottom", "Top") for b in ("centre", "right", "left")]
        answer = self._form("Page numbers", [("Style", "1", list(NUMBERS)), ("Place", places[0], places),
                                             ("First number", "1", None)], "Add to every page")
        if not answer:
            return
        style, place, first = answer
        if not (first.strip().isascii() and first.strip().isdigit()):
            messagebox.showwarning("PDF Editor", "The first number must be a whole number, such as 1.", parent=self.root)
            return
        self._change_pages(
            lambda: ([self.page], self.editor.number_pages(NUMBERS[style], place.lower(), int(first))),
            "Added to every page. Press Undo to go back. If you reorder pages later, the numbers do not follow.")

    # ----- convert and protect -----

    def _update_menu(self):
        has = self.editor is not None
        for label, usable in [("Set password...", has), ("Remove password...", has and self.editor.copy_protected),
                              ("Save as Word...", has), ("Save as Excel...", has), ("Make scans searchable", has),
                              ("Save smaller copy...", has), ("Save pages as pictures...", has)]:
            self.menu.entryconfigure(label, state="normal" if usable else "disabled")

    @contextlib.contextmanager
    def _busy(self, text):
        self.status.set(text)
        self.root["cursor"] = "watch"
        self.root.update_idletasks()
        try:
            yield
        finally:
            self.root["cursor"] = ""

    def _try(self, action):
        """Run action. Returns False, after telling the user why, if it was refused."""
        try:
            action()
        except PdfError as e:
            self._hint()
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            return False
        return True

    def set_password(self):
        if not self.editor or not self.finish():
            return
        answer = self._form("Set password", [("New password", "", "secret"), ("Type it again", "", "secret")], "Set password",
                            "Keep it safe. A forgotten password cannot be recovered.")
        if not answer:
            return
        if not answer[0] or answer[0] != answer[1]:
            messagebox.showwarning("PDF Editor", "The two passwords are not the same, so nothing was changed." if any(answer)
                                   else "Type a password first.", parent=self.root)
            return
        self._protect(answer[0], "Done. The copies you save from now on will ask for this password. Press Save copy.")

    def remove_password(self):
        if self.editor and self.finish() and self.editor.copy_protected:
            self._protect("", "Done. The copies you save from now on will open without a password. Press Save copy.")

    def _protect(self, new, status):
        done = []

        def change():
            done.append(self._with_password(self.editor.path, lambda owner: self.editor.set_password(new, owner) or True))
        if self._try(change) and done[0]:
            self._refresh()
            self.status.set(status)

    def save_smaller(self):
        if not self.editor or not self.finish():
            return
        answer = self._form("Save smaller copy", [("Picture quality", list(SMALLER)[0], list(SMALLER))], "Next",
                            "Pictures and scanned pages lose detail. Other text stays sharp.")
        path = answer and self._ask_where("-small")
        if not path:
            return
        sizes = []
        with self._busy("Making a smaller copy..."):
            done = self._try(lambda: sizes.extend(self.editor.save_smaller(path, SMALLER[answer[0]])))
        if done:
            def shown(size):
                return f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{max(1, round(size / 1e3))} KB"
            self.status.set(f"{shown(sizes[0])} became {shown(sizes[1])}. Saved as {path}")

    def save_office(self, kind, ending, path=None):
        if not self.editor or not self.finish():
            return
        folder, name = os.path.split(os.path.abspath(self.editor.path))
        path = path or self._right_ending(filedialog.asksaveasfilename(
            parent=self.root, title=f"Save as {kind}", initialdir=folder, initialfile=os.path.splitext(name)[0] + ending,
            defaultextension=ending, filetypes=[(f"{kind} files", f"*{ending}")]), ending)
        if not path:
            return
        made, write = [], convert.to_word if kind == "Word" else convert.to_excel
        with self._busy(f"Making the {kind} file..."):
            done = self._try(lambda: made.append(write(self.editor, path, self._reading)))
        if done:
            count, note = made[0] if kind == "Excel" else (0, made[0])
            self.status.set((f"Found {count} table{'s' * (count > 1)}. " if count else "") + f"Saved as {path}")
            if note:
                messagebox.showinfo("PDF Editor", note, parent=self.root)

    def _reading(self, number):
        self.status.set(f"Reading page {number + 1} of {self.editor.doc.page_count}...")
        self.root.update_idletasks()

    def make_searchable(self):
        if not self.editor or not self.finish():
            return
        result = []
        with self._busy("Reading the pages..."):
            done = self._try(lambda: result.append(self.editor.make_searchable(self._reading)))
        if done:
            pages, missed = result[0]
            self._refresh()
            self.status.set(f"Done. You can now search and copy the words on {pages} page{'s' * (pages > 1)}. Press Save copy."
                            + (f" {missed} pieces of text could not be added." if missed else ""))

    def save_pictures(self):
        if not self.editor or not self.finish():
            return
        chosen, count = self._chosen(), self.editor.doc.page_count
        some = f"Chosen page{'s' * (len(chosen) > 1)} ({len(chosen)})"
        pages = ["All pages", some] if len(chosen) == 1 else [some, "All pages"]
        answer = self._form("Save pages as pictures", [
            ("Pages", pages[0], pages), ("Kind", "PNG", ["PNG", "JPG"]), ("Detail", list(DETAIL)[1], list(DETAIL))], "Next")
        folder = answer and filedialog.askdirectory(parent=self.root, title="Where to put the folder of pictures",
                                                    initialdir=os.path.dirname(os.path.abspath(self.editor.path)))
        if not folder:
            return
        numbers = chosen if answer[0] == some else list(range(count))
        made = []
        with self._busy("Saving pictures..."):
            done = self._try(lambda: made.append(
                self.editor.save_pictures(numbers, folder, answer[1].lower(), DETAIL[answer[2]])))
        if done:
            self.status.set(f"Saved {len(numbers)} picture{'s' * (len(numbers) > 1)} in {os.path.normpath(made[0])}")

    def from_pictures(self):
        if not self.finish() or not self._ask_to_save():
            return
        paths = filedialog.askopenfilenames(parent=self.root, title="Choose the pictures, one page for each", filetypes=PICTURES)
        if not paths:
            return
        paths = sorted(paths, key=lambda p: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p)])
        folder, name = os.path.split(paths[0])
        path = self._right_ending(filedialog.asksaveasfilename(
            parent=self.root, title="Save the new PDF as", initialdir=folder, initialfile=os.path.splitext(name)[0] + ".pdf",
            defaultextension=".pdf", filetypes=[("PDF files", "*.pdf")]))
        if not path:
            return
        with self._busy("Making the PDF..."):
            done = self._try(lambda: pictures_to_pdf(paths, path, self.editor.sources if self.editor else ()))
        if done:
            self._load(path)
            self.status.set(f"Saved as {path}. Drag pages on the left to change their order.")

    def _form(self, title, rows, yes, note=""):
        """Ask for a few values. rows are (label, value, choices, None or "secret"). Returns the values, or None."""
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=16)
        frame.pack()
        boxes, answer = [], []
        for i, (label, value, choices) in enumerate(rows):
            ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w", padx=(0, 12), pady=4)
            if isinstance(choices, list):
                box = ttk.Combobox(frame, values=choices, state="readonly", width=max(20, *map(len, choices)))
                box.set(value)
            else:
                box = ttk.Entry(frame, width=23, show="\u2022" if choices else "")
                box.insert(0, value)
            box.grid(row=i, column=1, sticky="ew", pady=4)
            boxes.append(box)

        def done(event=None):
            answer.extend(b.get() for b in boxes)
            window.destroy()

        if note:
            ttk.Label(frame, text=note).grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(8, 0))
        row = ttk.Frame(frame)
        row.grid(row=len(rows) + 1, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(row, text=yes, command=done).pack(side="left", padx=4)
        ttk.Button(row, text="Cancel", command=window.destroy).pack(side="left")
        window.bind("<Return>", done)
        window.bind("<Escape>", lambda e: window.destroy())
        window.geometry(f"+{self.root.winfo_rootx() + 200}+{self.root.winfo_rooty() + 150}")
        boxes[0].focus_set()
        window.grab_set()
        window.wait_window()
        return answer or None

    def extract_pages(self):
        if not self.editor or not self.finish():
            return
        chosen = self._chosen()
        path = self._ask_where("-pages")
        if path:
            try:
                self.editor.extract(chosen, path)
            except PdfError as e:
                messagebox.showwarning("PDF Editor", str(e), parent=self.root)
                return
            self.status.set(f"Saved {len(chosen)} page{'s' * (len(chosen) > 1)} as {path}")

    def _with_password(self, path, action):
        """Run action(password), asking until it is right. Returns None if the user gives up."""
        password = ""
        while True:
            try:
                return action(password)
            except NeedsPassword as e:
                password = simpledialog.askstring(
                    "Password needed", f"{os.path.basename(path)}\n\n{e}", show="\u2022", parent=self.root)
                if not password:
                    return None

    def _right_ending(self, path, *endings):
        """The path, or None after a warning: a PDF named .docx would not open in anything."""
        endings = endings or (".pdf",)
        if path and not path.lower().endswith(endings):
            messagebox.showwarning("PDF Editor", f"Nothing was saved. The name must end in {' or '.join(endings)}, "
                                   "or the file will not open.", parent=self.root)
            return None
        return path

    def _ask_where(self, ending, *endings):
        folder, name = os.path.split(os.path.abspath(self.editor.path))
        return self._right_ending(filedialog.asksaveasfilename(
            parent=self.root, initialdir=folder, initialfile=os.path.splitext(name)[0] + ending + ".pdf",
            defaultextension=".pdf", filetypes=[("PDF files", "*.pdf")]), *endings)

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
        self.page = min(self.page, pages - 1)  # undoing an added PDF can leave fewer pages
        self._list_pages()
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
        elif self.mode.get() == "comment":
            self.targets = self.editor.marks(self.page, pymupdf.PDF_ANNOT_TEXT)
        elif self.mode.get() == "highlight":
            self.targets = self.editor.marks(self.page, pymupdf.PDF_ANNOT_HIGHLIGHT)
        elif self.mode.get() == "draw":
            self.targets = self.editor.marks(self.page, *DRAWINGS)
        elif self.mode.get() == "move":
            self.targets = self.editor.pictures(self.page)
        star = "*" if self.editor.dirty else ""
        self.root.title(f"{star}{os.path.basename(self.editor.path)} - PDF Editor")

    def _hint(self):
        if self.editor and self.mode.get() in ("edit", "paragraph") and not self.targets:
            if self.editor.doc[self.page].get_images():
                self.status.set("This page looks like a scan. Press \"Read this scan\", then use Edit text.")
            else:
                self.status.set("There is nothing to edit here in this mode.")
        elif self.editor and self.mode.get() == "move" and not self.targets:
            self.status.set("There are no pictures on this page that can be moved.")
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
        if self.mode.get() == "move":
            return min(inside, default=None, key=lambda t: abs(t.rect))
        # Boxes of tight lines overlap, so take the one whose middle is nearest.
        return min(inside, default=None, key=lambda t: abs((t.rect.y0 + t.rect.y1) / 2 - point.y))

    def _highlight(self, target):
        self.hot = target
        self.canvas.delete("hot")
        if target is not None:
            box = self._to_canvas(target.rect)
            self.canvas.create_rectangle(*box, outline="#0067c0", width=2, tags="hot")
            if isinstance(target, Picture):
                self.canvas.create_rectangle(box[2] - GRIP, box[3] - GRIP, box[2] + GRIP, box[3] + GRIP,
                                             fill="#0067c0", outline="white", tags="hot")

    def _hover(self, event):
        if self.box or not self.editor:
            return
        target = self._at(self._to_page(event))
        if self.mode.get() == "move":  # a picture stays chosen until another is clicked
            self.canvas["cursor"] = "sizing" if self._on_grip(event) else "fleur" if target else ""
            return
        if target is not self.hot:
            self._highlight(target)
            if self.mode.get() == "comment":
                self.status.set(" ".join(target.text.split()) if target else HINTS["comment"])
        plain = self.mode.get() in ("edit", "paragraph")
        self.canvas["cursor"] = "hand2" if target else "" if plain else "crosshair"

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
        if self.mode.get() in DRAGGED:
            self.start = self._on_page(event)
            self.path = [self.start]
            return
        if self.mode.get() == "move":
            self.resizing = self._on_grip(event)
            if not self.resizing:
                self._highlight(self._at(point))
            self.start = point if self.hot else None
            return
        target = self._at(point)
        if target is not None:
            self._edit(target)
        elif self.mode.get() == "comment" and point in self.editor.doc[self.page].rect:
            self._type_box(pymupdf.Rect(point.x, point.y, point.x + 200, point.y + 30), "", 11,
                           lambda text: self.editor.add_comment(self.page, point, text) or "", many=True)

    def _on_page(self, event):
        """The point under the pointer, or the nearest one on the page."""
        point, page = self._to_page(event), self.editor.doc[self.page].rect
        return pymupdf.Point(min(max(point.x, 0), page.x1), min(max(point.y, 0), page.y1))

    def _on_grip(self, event):
        if not isinstance(self.hot, Picture):
            return False
        _, _, x, y = self._to_canvas(self.hot.rect)
        return max(abs(self.canvas.canvasx(event.x) - x), abs(self.canvas.canvasy(event.y) - y)) <= GRIP + 2

    def _new_box(self, end):
        """Where the chosen picture goes if it is let go at end."""
        old, page = self.hot.rect, self.editor.doc[self.page].rect
        if self.resizing:  # keep the proportions
            times = max((end.x - old.x0) / old.width, (end.y - old.y0) / old.height, 12 / old.width, 12 / old.height)
            times = min(times, max(1, min((page.x1 - old.x0) / old.width, (page.y1 - old.y0) / old.height)))
            return pymupdf.Rect(old.x0, old.y0, old.x0 + old.width * times, old.y0 + old.height * times)
        by = end - self.start
        x = min(max(old.x0 + by.x, 0), max(0, page.x1 - old.width))
        y = min(max(old.y0 + by.y, 0), max(0, page.y1 - old.height))
        return pymupdf.Rect(x, y, x + old.width, y + old.height)

    def _choose_picture(self, box):
        """Mark the picture that was put in box, after the page was redrawn."""
        def away(t):
            return abs((t.rect.tl + t.rect.br) / 2 - (box.tl + box.br) / 2)
        near = [t for t in self.targets if away(t) < 3]
        self._highlight(near[-1] if near else None)

    def _ask_picture(self):
        return filedialog.askopenfilename(parent=self.root, title="Choose a picture", filetypes=PICTURES)

    def _replace_picture(self, event=None):
        if self.mode.get() == "move" and isinstance(self.hot, Picture):
            picture, self.start = self.hot, None
            path = self._ask_picture()
            if path and self._apply(lambda: self.editor.replace_picture(self.page, picture, path) or ""):
                self._choose_picture(picture.rect)

    def _delete_picture(self, event=None):
        if self.mode.get() == "move" and isinstance(self.hot, Picture):
            picture = self.hot
            self._apply(lambda: self.editor.delete_picture(self.page, picture) or "")

    def _pull(self, event):
        """Show what a drag on the page covers."""
        if self.start is None:
            return
        end = self._on_page(event)
        self.canvas.delete("pull")
        shape = self.shape.get() if self.mode.get() == "draw" else ""
        if shape in ("Pen", "Line", "Arrow"):
            self.path.append(end)
            points = self.path if shape == "Pen" else [self.start, end]
            self.canvas.create_line(*[v for p in points for v in self._to_canvas(p)], width=2, fill="#0067c0",
                                    arrow="last" if shape == "Arrow" else None, tags="pull")
            return
        if shape == "Circle":
            self.canvas.create_oval(*self._to_canvas(pymupdf.Rect(self.start, end).normalize()),
                                    outline="#0067c0", width=2, tags="pull")
            return
        if self.mode.get() == "move":
            self.canvas.create_rectangle(*self._to_canvas(self._new_box(end)), outline="#0067c0", width=2, dash=(4, 3), tags="pull")
            return
        boxes = self.editor.selection(self.page, self.start, end) if self.mode.get() == "highlight" else []
        for box in boxes or [pymupdf.Rect(self.start, end).normalize()]:
            self.canvas.create_rectangle(*self._to_canvas(box), outline="#0067c0", width=2, tags="pull")

    def _release(self, event):
        self.canvas.delete("pull")
        start, self.start = self.start, None
        if start is None:
            return
        end = self._on_page(event)
        if self.mode.get() == "move":
            if abs(end - start) * self.zoom * self.scale > 4:
                self.start = start
                picture, new = self.hot, self._new_box(end)
                self.start = None
                if self._apply(lambda: self.editor.move_picture(self.page, picture, new)):
                    self._choose_picture(new)
            return
        box, mode = pymupdf.Rect(start, end).normalize(), self.mode.get()
        moved = max(box.width, box.height) * self.zoom * self.scale > 5
        if mode == "picture":
            path = self._ask_picture()
            if path:
                self.mode.set("move")  # so it can be put in place at once
                placed = []
                if self._apply(lambda: placed.append(self.editor.add_picture(self.page, path, box)) or ""):
                    self._choose_picture(placed[0])
                    if self.hot:
                        self.status.set("Added. " + HINTS["move"])
                else:
                    self.mode.set("picture")
        elif mode in ("highlight", "draw"):
            if moved and mode == "draw":
                points = self.path if self.shape.get() == "Pen" else [start, end]
                self._apply(lambda: self.editor.add_drawing(
                    self.page, self.shape.get().lower(), points, COLOURS[self.colour.get()]) or "")
            elif moved:
                self._apply(lambda: self.editor.highlight(self.page, start, end) or "")
            elif self._at(end):
                self._edit(self._at(end))
        elif moved:
            notes = []
            if self._apply(lambda: notes.append(self.editor.black_out(self.page, box)) or
                           "Blacked out. Press Undo to go back. Your original file still has the details."):
                if notes[0]:
                    messagebox.showwarning("PDF Editor", notes[0], parent=self.root)

    def _edit(self, target):
        if isinstance(target, Picture):
            self._replace_picture()
        elif isinstance(target, Mark):
            if self.mode.get() != "comment":
                self._apply(lambda: self.editor.remove_mark(self.page, target.xref) or "")
            else:
                r = target.rect
                self._type_box(pymupdf.Rect(r.x0, r.y0, r.x0 + 200, r.y0 + 30), target.text, 11,
                               lambda text: self.editor.set_comment(self.page, target.xref, text) or "", many=True)
        elif isinstance(target, Paragraph):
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
            x0 = max(MARGIN, min(x0, self.canvas.canvasx(self.canvas.winfo_width()) - width))  # keep it in view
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
        self.thumbs.pop(self.page, None)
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
        if path:
            self._load(path)

    def _load(self, path):
        try:
            editor = self._with_password(path, lambda password: Editor(path, password))
        except PdfError as e:
            messagebox.showwarning("PDF Editor", str(e), parent=self.root)
            return
        if editor is None:
            return
        self.editor, self.page = editor, 0
        self.thumbs.clear()
        self.pages.delete(*self.pages.get_children())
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
        path = self._ask_where("-edited", ".pdf", ".docx", ".xlsx")
        if not path:
            return False
        for kind, ending in (("Word", ".docx"), ("Excel", ".xlsx")):
            if path.lower().endswith(ending):
                self.save_office(kind, ending, path)
                return False  # the changes are not in a PDF yet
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
            self.thumbs.clear()
            self._refresh()
            self.status.set("Undone.")

    def turn(self, by):
        if self.editor and self.finish() and 0 <= self.page + by < self.editor.doc.page_count:
            self.show(self.page + by)

    def show(self, page):
        self.page = page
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
        locked = os.path.join(folder, "locked.pdf")
        doc.new_page().insert_text((72, 100), "Second page")
        doc.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test", owner_pw="test")
        pages = Editor(locked, "test")
        pages.arrange([1])
        pages.save(copy)
        kept = Editor(copy, "test").doc
        assert kept.page_count == 1 and "Second page" in kept[0].get_text() and pymupdf.open(copy).needs_pass
        lines.append("pages ok")
        marked = Editor(source)
        marked.black_out(0, pymupdf.Rect(60, 85, 200, 106))
        marked.add_comment(0, pymupdf.Point(300, 300), "Checked")
        marked.save(copy)
        page = Editor(copy).doc[0]
        assert page.get_pixmap().pixel(100, 95) == (0, 0, 0) and page.first_annot.info["content"] == "Checked"
        lines.append("marks ok")
        drawn = Editor(source)
        drawn.watermark("DRAFT", (0.5, 0.5, 0.5))
        drawn.number_pages("Page {n}", "bottom centre")
        drawn.add_drawing(0, "arrow", [(300, 300), (400, 350)], (1, 0, 0))
        page.get_pixmap(dpi=40).save(os.path.join(folder, "small.png"))
        drawn.add_picture(0, os.path.join(folder, "small.png"), pymupdf.Rect(300, 400, 400, 500))
        drawn.move_picture(0, drawn.pictures(0)[0], pymupdf.Rect(100, 400, 170, 500))
        drawn.save(copy)
        page = Editor(copy).doc[0]
        assert "Page 1" in page.get_text() and page.first_annot and any(abs(i["bbox"][3] - 500) < 1 for i in page.get_image_info())
        lines.append("extras ok")
        drawn.set_password("test two")
        drawn.save(copy)
        assert pymupdf.open(copy).needs_pass and Editor(copy, "test two").doc.page_count == 1
        made = drawn.save_pictures([0], folder, "jpg", 96)
        pictures_to_pdf([os.path.join(made, os.listdir(made)[0])], os.path.join(folder, "back.pdf"))
        assert Editor(source).save_smaller(os.path.join(folder, "small.pdf"), 96)[1] > 0
        lines.append("convert ok")
        reader = Editor(source)
        assert reader.make_searchable() == (1, 0) and reader.doc[0].search_for("Smith")
        convert.to_word(reader, os.path.join(folder, "bill.docx"))
        assert convert.to_excel(reader, os.path.join(folder, "bill.xlsx"))[0] == 1
        lines.append("office ok")
    except Exception as e:
        lines.append(f"FAILED {type(e).__name__}: {e}")
    with open(os.path.join(folder, "selftest.txt"), "w") as f:
        f.write("\n".join(lines))
    return 0 if lines[-1] == "office ok" else 1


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
