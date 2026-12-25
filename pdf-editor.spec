# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
# Build recipe: pyinstaller --noconfirm pdf-editor.spec
from PyInstaller.utils.hooks import collect_all

datas, binaries, hidden = collect_all("winrt")
a = Analysis(["app.py"], datas=datas, binaries=binaries, hiddenimports=hidden, excludes=["pymupdf.layout"])


def used(entry):  # PyMuPDF ships 50 MB of page-layout models this app never loads
    return not entry[0].replace("\\", "/").startswith("pymupdf/layout/")


exe = EXE(PYZ(a.pure), a.scripts, list(filter(used, a.binaries)), list(filter(used, a.datas)),
          name="PDF Editor", console=False)
