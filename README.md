# PDF Editor: a free, offline Adobe Acrobat alternative for Windows

Edit text in a PDF, convert it to Word or Excel, combine pages, black out private details, add your signature and set passwords. Free and open source.

- **Private:** it works offline. Your files are never uploaded.
- **Simple:** one file to download. No account, no installation, no watermark added to your work.
- **Safe:** it never changes your original file. Edits are saved as a copy.

**Download:** get `PDF Editor.exe` from the [latest release](../../releases/latest) and double-click it. There is nothing to install. The app is not signed, so Windows may show an "unknown publisher" warning the first time.

![Changing the pick-up date on an order by typing over it](screenshots/edit.png)

## What it does

- **Edit text:** click a word, date or number, type the new one, press Enter. The old text is removed from the page, not covered up.
- **Paragraph:** rewrite a block of text and it wraps to the same width.
- **Add text:** click an empty spot and type.
- **Form fields:** fill in text boxes, tick boxes and drop-downs.
- **Pages:** combine PDFs, and reorder, rotate, delete or extract pages.
- **Highlight and comment:** drag across text to highlight it, or click to leave a comment. Click one to change or remove it.
- **Pictures:** place a picture or an image of your signature. Move, resize, replace or delete pictures, including many that were already in the PDF.
- **Draw:** freehand lines, straight lines, arrows, boxes and circles.
- **Watermark and page numbers:** add them to every page at once.
- **Black out:** drag a box over private details. The text and picture parts under it are removed from the copy, not just covered.
- **Passwords:** open protected files, and set, change or remove the password on the copy you save.
- **Word and Excel:** save a PDF as a Word file you can edit, or its tables as an Excel file with real numbers.
- **Searchable scans:** add invisible words to scanned pages, so you can search and copy them.
- **Smaller files:** save a copy with lighter pictures.
- **Pictures and PDFs:** save pages as PNG or JPG pictures, or turn pictures into a PDF.
- **Totals:** when a number changes, it offers to update the sums that depend on it. Nothing changes without your yes.
- **Scans:** reads scanned pages with the text recognition built into Windows, so words in a picture can be changed too.

| Black out, highlight, comment and sign | Draw, move pictures and add a watermark |
|---|---|
| ![An order with the name blacked out, the total highlighted, a comment and a signature](screenshots/marks.png) | ![An order with a DRAFT watermark, a circled total, an arrow and a signature being moved](screenshots/extras.png) |

| Totals follow your change, if you agree | Scanned pages can be edited too |
|---|---|
| ![A list of old and new totals with tick boxes](screenshots/totals.png) | ![Changing a name on a scanned page](screenshots/scan.png) |

| Combine, reorder and rotate pages | Lock a copy with a password |
|---|---|
| ![A list of small page pictures with two pages chosen](screenshots/pages.png) | ![Typing a new password twice](screenshots/protect.png) |

The same order as a PDF, saved as Word, and its table saved as Excel:

![A bakery order as a PDF, as a Word page and as rows in Excel](screenshots/office.png)

Only change documents you have the right to change.

## Compared with Adobe Acrobat

It covers everyday PDF work, not everything Acrobat does. It cannot yet create form fields, compare two PDFs or sign with a digital certificate. To sign, you place a picture of your signature.

## Limits

- If the PDF's font cannot be reused, the closest one is used.
- Edits on scans are approximate. Handwriting is not supported.
- It cannot write Indian scripts, Arabic or Hebrew.
- Black out works on one place at a time. It warns when it finds the same words elsewhere in the file, but it cannot remove them from bookmarks or the document title, and it does not check words inside pictures or attached files. Check the copy before you share it.
- A watermark or page numbers can be undone until you close the file, not after. Page numbers do not follow later reordering.
- Some pictures cannot be moved, such as full-page scans.
- A forgotten password cannot be recovered. Removing a file's protection needs its password.
- Simple letters, invoices and tables convert well to Word and Excel. Pages with columns, code or decorative layouts need tidying up, and drawn shapes, charts and slanted or sideways text are left out. Check the numbers before you rely on them.
- Words read from scans can contain mistakes.
- In a smaller copy, pictures and scanned pages lose some detail. Print (CMYK) photos and pure black and white scans are left as they are.
- Totals are checked one page at a time.
- Editing a digitally signed PDF makes the signature invalid in the copy.

## Build it yourself

Needs Windows and Python 3.11.

    python -m venv .venv
    .venv\Scripts\python -m pip install --no-deps -r requirements.txt
    .venv\Scripts\python -m pytest
    .venv\Scripts\pyinstaller --noconfirm pdf-editor.spec

`--no-deps` is deliberate: `requirements.txt` already lists everything needed.

## Licence

Copyright (C) 2026 Yashsingh831. If you share this app or a changed version of it, keep this notice, say what you changed, and share your source code under the same licence.

GNU Affero General Public License v3.0, see [LICENSE](LICENSE). It is built on [PyMuPDF](https://github.com/pymupdf/PyMuPDF) (AGPL-3.0) and [PyWinRT](https://github.com/pywinrt/pywinrt) (MIT), and packaged with [PyInstaller](https://pyinstaller.org).

This project is not affiliated with or endorsed by Adobe. Adobe and Acrobat are trademarks of Adobe.
