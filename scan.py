# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""Reads text from a picture with the recogniser built into Windows (offline)."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

import pymupdf
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter


class NoLanguage(Exception):
    pass


async def _recognise(pix):
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise NoLanguage
    writer = DataWriter()
    writer.write_bytes(pymupdf.Pixmap(pix, 1).samples)  # 4 bytes per pixel
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.RGBA8, pix.width, pix.height
    )
    bitmap = SoftwareBitmap.convert(bitmap, BitmapPixelFormat.BGRA8)
    result = await engine.recognize_async(bitmap)
    return [
        [(w.text, w.bounding_rect.x, w.bounding_rect.y, w.bounding_rect.width, w.bounding_rect.height) for w in line.words]
        for line in result.lines
    ]


def read(pix, zoom):
    """Return [(rect in page units, phrase)]; words far apart become separate phrases."""
    # Its own thread: the window's thread cannot wait on Windows calls.
    with ThreadPoolExecutor(1) as pool:
        lines = pool.submit(lambda: asyncio.run(_recognise(pix))).result()
    phrases = []
    for line in lines:
        previous = None
        for text, x, y, w, h in line:
            rect = pymupdf.Rect(x, y, x + w, y + h) / zoom
            if previous is not None and rect.x0 - previous.x1 < max(rect.height, previous.height):
                phrases[-1] = (phrases[-1][0] | rect, phrases[-1][1] + " " + text)
            else:
                phrases.append((rect, text))
            previous = rect
    return phrases
