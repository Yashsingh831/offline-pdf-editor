# Copyright (C) 2026 Yashsingh831
# SPDX-License-Identifier: AGPL-3.0-only
"""Works out which totals follow from a changed number. It only suggests; nothing is applied here.

A total is suggested only if the same sum gave the right answer before the change.
shortcut: looks at one page at a time, extend when an invoice's lines and total sit on different pages.
"""
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations, product

NUMBER = re.compile(r"\d(?:[\d.,]|[ \u00a0'’](?=\d{3}))*")
SUBTOTAL = re.compile(r"sub\s*-?\s*total|net (amount|total)|taxable", re.I)
TOTAL = re.compile(r"total|amount due|balance|payable", re.I)
TAX = re.compile(r"\b([csi]?gst|vat|tax|hst|pst)\b", re.I)
MINUS = re.compile(r"discount|less\b|paid|deposit|credit", re.I)
PLUS = re.compile(r"shipping|delivery|postage|freight|handling|fee\b", re.I)
RATE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")


@dataclass
class Number:
    value: Decimal
    start: int
    end: int
    places: int
    point: str


def parse(text):
    """The last number in text, or None if there is none or it could be read two ways."""
    matches = list(NUMBER.finditer(text))
    if not matches or text[matches[-1].end():].lstrip().startswith("%"):
        return None
    raw = matches[-1].group().rstrip(".,")
    start = matches[-1].start()
    point = max(".,", key=raw.rfind) if re.search(r"[.,]", raw) else ""
    tail = len(raw) - raw.rfind(point) - 1 if point else 0
    if point and tail == 3:
        if point == "." and raw.count(".") == 1 and "," not in raw:
            return None  # 1.250 is 1250 in some countries and 1.25 in others
        if raw.count(point) > 1 or not re.search(r"[.,]", raw.replace(point, "")):
            point, tail = "", 0  # it separates thousands
    whole, part = (raw[: raw.rfind(point)], raw[raw.rfind(point) + 1:]) if point else (raw, "")
    value = Decimal(re.sub(r"\D", "", whole) + "." + (part or "0"))
    before = text[:start].rstrip(" $€£₹¥")
    if before.endswith(("-", "(")) and not before[:-1].strip(" $€£₹¥") and (before[-1] == "-" or text.rstrip().endswith(")")):
        value = -value
    return Number(value, start, start + len(raw), tail, point)


def _group(digits, mark, indian):
    head, tail = digits[:-3], digits[-3:]
    step = 2 if indian else 3
    parts = []
    while head:
        parts.insert(0, head[-step:])
        head = head[:-step]
    return mark.join(parts + [tail])


def _write(text, number, value, samples):
    """Put value into text, keeping its style. samples are other numbers that show the grouping."""
    whole, _, part = f"{abs(value):.{number.places}f}".partition(".")
    raw = text[number.start:number.end]
    for sample in [raw, *samples]:
        body = sample[: sample.rfind(number.point)] if number.point and number.point in sample else sample
        marks = re.findall(r"\D", body)
        if marks:
            whole = _group(whole, marks[-1], bool(re.search(r"\D\d\d\D", body)))
            break
        if len(body) > 3:
            break  # written without grouping
    return text[: number.start] + whole + (number.point + part if part else "") + text[number.end:]


def suggest(units, index, new_text):
    """Return ([(index, new text)], [index of totals that could not be confirmed])."""
    old = [parse(u.text) for u in units]
    new_number = parse(new_text)
    rate_changed = RATE.search(units[index].text) and RATE.search(new_text)
    if not rate_changed and (not old[index] or not new_number or old[index].value == new_number.value):
        return [], []

    rows = []
    for i in sorted(range(len(units)), key=lambda i: units[i].origin.y):
        if rows and abs(units[rows[-1][-1]].origin.y - units[i].origin.y) < 4:
            rows[-1].append(i)
        else:
            rows.append([i])

    was = {i: n.value for i, n in enumerate(old) if n}
    now = dict(was)
    if new_number:
        now[index] = new_number.value
    texts = {i: u.text for i, u in enumerate(units)}
    new_texts = {**texts, index: new_text}

    def rounded(value, i):
        return value.quantize(Decimal(1).scaleb(-old[i].places), ROUND_HALF_UP)

    def follow(target, sum_of):
        """Recalculate target if sum_of gave its old value and gives another now."""
        if target not in was or rounded(sum_of(was, texts), target) != was[target]:
            return False
        after = rounded(sum_of(now, new_texts), target)
        if target != index and after != was[target]:
            now[target] = after
        return True

    lines, summary = [], []  # (index of the amount, label)
    for row in rows:
        row.sort(key=lambda i: units[i].rect.x0)
        numbers = [i for i in row if i in was]
        if not numbers:
            continue
        amount = numbers[-1]
        own = units[amount].text[: old[amount].start]
        label = " ".join([units[i].text for i in row if i != amount] + [own])
        kind = next((k for k, p in [("sub", SUBTOTAL), ("total", TOTAL), ("tax", TAX), ("minus", MINUS), ("plus", PLUS)]
                     if p.search(label)), None)
        if kind == "total" and TAX.search(label) and RATE.search(label):
            kind = "tax"
        if kind:
            summary.append((amount, kind, row))
            continue
        for a, b in combinations(numbers[:-1], 2):
            if follow(amount, lambda v, t, a=a, b=b: v[a] * v[b]):
                break
        lines.append(amount)

    if not summary:
        return _result(units, old, was, now, index, new_text, [])
    edge = units[summary[0][0]].rect
    lines = [i for i in lines if units[i].rect.y0 < edge.y0
             and (abs(units[i].rect.x1 - edge.x1) < 4 or abs(units[i].rect.x0 - edge.x0) < 4)]

    def rate(row, t):
        found = [m for i in row for m in RATE.findall(t[i])]
        return Decimal(found[-1].replace(",", ".")) / 100 if found else None

    subs = [s for s in summary if s[1] == "sub"]
    totals = [s for s in summary if s[1] == "total"]
    extras = [s for s in summary if s[1] in ("tax", "minus", "plus")]

    def signed(v, extra, sign):
        return v[extra[0]] * sign if v[extra[0]] > 0 else v[extra[0]]

    def outcomes(before):
        """Each way the extras above a total may count: a discount is taken off, the rest is added, or not used."""
        usable = [e for e in extras if units[e[0]].origin.y < before]
        for used in product((True, False), repeat=len(usable)):
            yield [(e, -1 if e[1] == "minus" else 1) for e, u in zip(usable, used) if u]

    # Which lines make up the invoice? The longest run that adds up to the subtotal or total.
    base = None
    for first in range(len(lines)):
        run = lines[first:]

        def line_sum(v, t, run=run):
            return sum(v[i] for i in run)

        if subs:
            hit = follow(subs[0][0], line_sum)
        else:
            hit = any(
                rounded(line_sum(was, texts) + sum(signed(was, e, s) for e, s in way), totals[0][0]) == was[totals[0][0]]
                for way in outcomes(units[totals[0][0]].origin.y)
            ) if totals else False
        if hit:
            base = line_sum
            break
    unsure = []
    if subs:
        if base is None:
            unsure.append(subs[0][0])
        base = lambda v, t: v[subs[0][0]]
    if base is None:
        targets = [t[0] for t in totals]
        touches = index in lines or index in [e[0] for e in extras] or now != was and any(now[i] != was[i] for i in lines)
        return _result(units, old, was, now, index, new_text, targets if touches else [])

    for amount, kind, row in extras:
        if rate(row, texts) is None or rate(row, new_texts) is None:
            continue
        discounts = [e for e in extras if e[1] == "minus" and e[0] != amount and units[e[0]].origin.y < units[amount].origin.y]
        if not follow(amount, lambda v, t: base(v, t) * rate(row, t)):
            if not follow(amount, lambda v, t: (base(v, t) + sum(signed(v, d, -1) for d in discounts)) * rate(row, t)):
                unsure.append(amount)
    for position, (amount, _, _) in enumerate(totals):
        ways = [lambda v, t, way=way: base(v, t) + sum(signed(v, e, s) for e, s in way)
                for way in outcomes(units[amount].origin.y)]
        if position:
            ways.append(lambda v, t, i=totals[position - 1][0]: v[i])
        if not any(follow(amount, way) for way in ways):
            unsure.append(amount)

    changed = any(now[i] != was[i] for i in now) or bool(rate_changed)
    only_total = [i for i in now if now[i] != was[i]] == [index] and index in [t[0] for t in totals]
    return _result(units, old, was, now, index, new_text, unsure if changed and not only_total else [])


def _result(units, old, was, now, index, new_text, unsure):
    samples = [units[i].text[old[i].start:old[i].end] for i in was if i != index]
    new = parse(new_text)
    if new:
        samples.insert(0, new_text[new.start:new.end])
    # A number with thousands marks says more than a short one that needs none.
    samples.sort(key=lambda s: len(re.sub(r"\D", "", s)) < 6)
    found = [(i, _write(units[i].text, old[i], now[i], samples)) for i in now if i != index and now[i] != was[i]]
    return found, [i for i in unsure if i != index]
