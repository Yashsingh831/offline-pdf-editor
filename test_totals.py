# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
from types import SimpleNamespace as NS

import pymupdf
import pytest

from totals import suggest


def page(*rows):
    """Each row is [(right edge, text), ...]; rows run down the page."""
    return [
        NS(text=t, rect=pymupdf.Rect(x - 6 * len(t), 100 + 20 * y - 10, x, 100 + 20 * y), origin=pymupdf.Point(0, 100 + 20 * y))
        for y, row in enumerate(rows) for x, t in row
    ]


def change(units, old, new):
    index = next(i for i, u in enumerate(units) if u.text == old)
    found, unsure = suggest(units, index, new)
    return {units[i].text if units[i].text != old else i: t for i, t in found}, [units[i].text for i in unsure]


FULL = page(
    [(100, "Invoice no 1042"), (500, "Date: 24/12/2026")],
    [(100, "Item"), (300, "Qty"), (400, "Price"), (500, "Amount")],
    [(100, "Design"), (300, "2"), (400, "500.00"), (500, "1,000.00")],
    [(100, "Hosting"), (300, "3"), (400, "50.00"), (500, "150.00")],
    [(400, "Subtotal"), (500, "1,150.00")],
    [(400, "VAT 20%"), (500, "230.00")],
    [(400, "Total"), (500, "$1,380.00")],
)


def test_full_cascade():
    found, unsure = change(FULL, "500.00", "600.00")
    assert found == {"1,000.00": "1,200.00", "1,150.00": "1,350.00", "230.00": "270.00", "$1,380.00": "$1,620.00"}
    assert unsure == []


def test_changing_amount_leaves_price_alone():
    found, _ = change(FULL, "150.00", "250.00")
    assert found == {"1,150.00": "1,250.00", "230.00": "250.00", "$1,380.00": "$1,500.00"}


def test_changing_only_total_or_name_suggests_nothing():
    assert change(FULL, "$1,380.00", "$1.00") == ({}, [])
    assert change(FULL, "Design", "Logo") == ({}, [])


def test_changing_rate():
    found, _ = change(FULL, "VAT 20%", "VAT 10%")
    assert found == {"230.00": "115.00", "$1,380.00": "$1,265.00"}


def test_inconsistent_invoice_is_left_alone():
    units = page([(100, "Design"), (500, "1,000.00")], [(100, "Total"), (500, "1,234.00")])
    assert change(units, "1,000.00", "2,000.00") == ({}, ["1,234.00"])


def test_no_subtotal_discount_and_label_in_same_text():
    units = page(
        [(100, "Work"), (500, "100.00")],
        [(100, "Travel"), (500, "50.00")],
        [(500, "Discount 10.00")],
        [(500, "Total: € 140.00")],
        [(500, "Amount due: € 140.00")],
    )
    found, unsure = change(units, "100.00", "200.00")
    assert found == {"Total: € 140.00": "Total: € 240.00", "Amount due: € 140.00": "Amount due: € 240.00"}
    assert unsure == []


@pytest.mark.parametrize("old, new, total, want", [
    ("1,25,000.00", "2,25,000.00", "₹1,25,000.00", "₹2,25,000.00"),
    ("1.250,50", "2.250,50", "1.250,50 €", "2.250,50 €"),
    ("1 250,00", "1 480,00", "1 250,00", "1 480,00"),
    ("950.00", "1950.00", "950.00", "1950.00"),
    ("950.00", "1,950.00", "950.00", "1,950.00"),
])
def test_number_styles(old, new, total, want):
    units = page([(100, "Work"), (500, old)], [(100, "Total"), (500, total)])
    found, _ = suggest(units, 1, new)
    assert found == [(3, want)]
