#!/usr/bin/env python3
"""List the filled-in values of an HMRC online tax return PDF, in page order.

Needs: pip install pdfplumber
Values are told apart from the printed form by their font. Run with --fonts
(output is masked, so safe to share) to check which font that is.
"""

import argparse
import re
import sys
from collections import Counter, defaultdict

import pdfplumber

# Regex matched against the font names used for filled-in values.
DEFAULT_VALUE_FONT = r"^Helvetica$"
# Forms where every value counts as SUPPLIED, and labels that do elsewhere.
SUPPLIED_FORMS = {"SA102"}
SUPPLIED_LABELS = [
    r"untaxed UK interest",
    r"^Payments to registered pension schemes where basic",
    r"^Gift Aid payments made",
]
# Names by (form, box), used in preference to the form's wording.
BOX_NAMES = {
    ("SA110", "1"): "Total tax due",
    ("SA110", "2"): "Total tax overpaid",
    ("SA110", "7"): "Underpaid tax, earlier years (in tax code)",
    ("SA110", "8"): "Underpaid tax, this year (in tax code)",
}
# Free-text notes to HMRC: collected, but not displayed for now.
NOTES = r"any other information"
NOTES_BOXES = {("SA110", "17")}
# SA110 boxes shown only when they are not zero.
HIDE_IF_ZERO = {("SA110", str(n)) for n in range(10, 17)}
# Repeated at the top of supplementary forms; ignored everywhere except SA100.
REPEATED_HEADER = r"Your name|Unique Taxpayer Reference"
# Hidden by --no-full.
SENSITIVE = (
    r"bank|building society|sort code|account|National Insurance|UTR|"
    r"Unique Taxpayer|NINO|date of birth|address|phone|postcode|your name"
)


def mask(text):
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "X", text))


def show_fonts(pdf):
    counts, samples = Counter(), defaultdict(list)
    for page in pdf.pages:
        for word in page.extract_words(extra_attrs=["fontname", "size"]):
            key = (word["fontname"], round(word["size"], 1))
            counts[key] += 1
            if len(samples[key]) < 5:
                samples[key].append(mask(word["text"]))
    for (font, size), n in counts.most_common():
        print(f"{font:40} {size:5}  {n:5} words  e.g. {' '.join(samples[(font, size)])}")


def group_lines(chars, gap_factor):
    """Join characters into runs; a wide gap or new baseline starts a new run."""
    lines = []
    for c in sorted(chars, key=lambda c: c["top"]):
        if lines and c["top"] - lines[-1][0]["top"] < 3:
            lines[-1].append(c)
        else:
            lines.append([c])
    runs = []
    # Left to right within each line, so neighbouring lines cannot interleave.
    for c in (c for line in lines for c in sorted(line, key=lambda c: c["x0"])):
        last = runs[-1] if runs else None
        if (
            last
            and abs(c["top"] - last["top"]) < 3
            and -c["size"] < c["x0"] - last["x1"] < c["size"] * gap_factor
        ):
            gap = c["x0"] - last["x1"]
            # Boxed entries are widely spaced: only printed text gets word spaces.
            if gap_factor < 1 and gap > c["size"] * 0.15:
                last["text"] += " "
            last["text"] += c["text"]
            last["x1"] = c["x1"]
        else:
            runs.append({k: c[k] for k in ("text", "x0", "x1", "top")})
    return runs


# Short names: (pattern found in the form's wording, name to show). Add your own.
SHORT_NAMES = [
    (r"^Untaxed UK interest", "Untaxed UK interest earned"),
    (r"^Your date of birth", "Date of birth"),
    (r"^Your name and address", "Date your address changed"),
    (r"^Outstanding debt included", "Outstanding debt in your tax code"),
    (r"^Issue address", "Address"),
    (r"employer.s name", "Employer’s name"),
    (r"PAYE tax reference", "Employer PAYE tax reference"),
    (
        r"^Payments to registered pension schemes where basic",
        "Paid into pension (relief at source)",
    ),
    (r"one.off.{0,3} payments in box 1\b", "One-off payments into pension (part of box 1)"),
    (r"^Gift Aid payments made in the year", "Gift Aid payments"),
]


BANK = (
    r"name of (the )?bank|account holder|sort code|^account number|"
    r"building society reference|nominee"
)
TITLES = {
    "SA101": "ADDITIONAL INFORMATION",
    "SA108": "CAPITAL GAINS",
    "SA110": "HMRC TAX CALCULATION",
}


def identity(label, text):
    """Which once-only personal detail a value is, if any."""
    compact = text.replace(" ", "")
    if re.fullmatch(r"[A-Z]{2}\d{6}[A-Z]", compact) or re.search(
        r"\bNINO\b|National Insurance number", label, re.IGNORECASE
    ):
        return "National Insurance Number"
    if re.search(r"Unique Taxpayer|\bUTR\b", label, re.IGNORECASE):
        return "UTR"
    if re.match(r"Your name$|Tax year 6 April", label, re.IGNORECASE):
        return "Your name"
    return None


def as_money(text, pound_on_form):
    """Return text as pounds and pence, or None if it is not an amount."""
    compact = re.sub(r"[£,]", "", text).strip()
    if pound_on_form:
        compact = re.sub(r"^(-?\d+) (\d\d)$", r"\1.\2", compact).replace(" ", "")
    found = re.fullmatch(r"-?\d+(\.\d{1,2})?", compact)
    if found and (pound_on_form or (found.group(1) and len(found.group(1)) == 3)):
        return f"£{float(compact):,.2f}"
    return None


def box_numbers(page):
    """The small bold numbers that label each box, such as 2 or 1.1."""
    words = page.extract_words(extra_attrs=["fontname", "size"])
    return [
        w
        for w in words
        if "Bold" in w["fontname"]
        and w["size"] < 7.6
        and re.fullmatch(r"\d{1,3}(\.\d)?", w["text"])
    ]


def describe(value, printed, boxes, middle):
    """Return (box number, wording) for a value, using its own column."""
    right = value["x0"] >= middle
    column = [b for b in boxes if (b["x0"] >= middle) == right]
    above = [b for b in column if b["top"] <= value["top"] + 4]
    lines = sorted(
        (p for p in printed if (p["x0"] >= middle) == right and re.search(r"[A-Za-z]", p["text"])),
        key=lambda p: (p["top"], p["x0"]),
    )
    if not above:
        before = [p for p in lines if p["top"] <= value["top"] + 4]
        return "", before[-1]["text"].strip() if before else "(no label found)"
    box = max(above, key=lambda b: b["top"])
    end = min(
        [b["top"] - 3 for b in column if b["top"] > box["top"] + 4]
        + [max(value["top"] - 2, box["top"] + 4)]
    )
    wording, last = [], box["top"]
    for p in lines:
        if box["top"] - 4 <= p["top"] < end and p["x1"] > box["x1"]:
            if p["top"] - last > 15:
                break
            wording.append(p["text"].strip())
            last = p["top"]
    wording = re.sub(rf"^{re.escape(box['text'])}\s+", "", " ".join(wording))
    return box["text"], wording or "(no label found)"


def short_name(wording):
    for pattern, name in SHORT_NAMES:
        if re.search(pattern, wording, re.IGNORECASE):
            return name
    name = re.split(r" [–—-] |\(|\.\s|\bread the notes\b", wording)[0].strip(" –—-,:")
    name = name or wording
    return name if len(name) <= 60 else name[:57].rsplit(" ", 1)[0] + "..."


# HMRC's per-page identifier: a long run of letters and digits.
PAGE_ID = r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9-]{24,}"

# SA100 page TR 2: (start of the printed heading, name to show)
TR2_QUESTIONS = [
    ("Employment", "Employment"),
    ("Self-employment", "Self-employment"),
    ("Partnership", "Partnership"),
    ("UKproperty", "UK property"),
    ("Foreign", "Foreign"),
    ("Trustsetc", "Trusts etc"),
    ("CapitalGains", "Capital Gains Tax summary"),
    ("Residenceandforeign", "Residence and FIG regime"),
    ("Additionalinformation", "Additional information"),
    ("Ifyouneedmore", "Separate supplementary pages"),
]


def tr2_answers(page, values, is_value):
    """Turn the marks on TR 2 into one row per question answered Yes."""
    printed = page.filter(lambda o: o.get("object_type") != "char" or not is_value(o))
    words = printed.extract_words(extra_attrs=["size"])
    options = [w for w in words if w["text"] in ("Yes", "No", "Number", "provided")]
    middle = page.width / 2
    headings = []
    for line in printed.extract_text_lines(return_chars=True):
        for right in (False, True):
            chars = [c for c in line["chars"] if (c["x0"] >= middle) == right and c["size"] > 10]
            title = "".join(c["text"] for c in chars).replace(" ", "").lstrip("0123456789")
            for start, name in TR2_QUESTIONS:
                if title.startswith(start):
                    headings.append((right, chars[0]["top"], name))
    answers, stray = defaultdict(dict), []
    for v in values:
        right = v["x0"] >= middle
        above = [h for h in headings if h[0] == right and h[1] < v["top"]]
        beside = [
            o for o in options if abs(o["top"] - v["top"]) < 15 and 0 <= v["x0"] - o["x1"] + 3 < 60
        ]
        if above and beside:
            question = max(above, key=lambda h: h[1])[2]
            answers[question][max(beside, key=lambda o: o["x1"])["text"]] = v["text"]
        else:
            stray.append(v)
    rows = []
    for number, (_, name) in enumerate(TR2_QUESTIONS, 1):
        box = str(number) if number <= 9 else ""
        a = answers.get(name, {})
        if "Yes" in a or "Number" in a:
            rows.append((box, name, a.get("Number", "Yes")))
        if "provided" in a:
            rows.append((box, "Computations provided", "Yes"))
    return rows, stray


def extract(pdf, font_re):

    def is_value(c):
        return bool(font_re.search(c["fontname"]))

    form, form_page = "UNKNOWN", 0
    for number, page in enumerate(pdf.pages, 1):
        # Drop the oversized watermark lettering so it cannot pollute headings.
        page = page.filter(lambda o: o.get("object_type") != "char" or o["size"] < 30)
        text = page.extract_text() or ""
        found = re.search(r"\bSA1\d\d[A-Z]{0,3}\b", text)
        if found and found.group() != form:
            form, form_page = found.group(), 0
        form_page += 1
        values = group_lines([c for c in page.chars if is_value(c)], 2.2)
        printed = group_lines([c for c in page.chars if not is_value(c) and c["text"].strip()], 0.9)
        for v in values:
            v["text"] = " ".join(v["text"].split())
        values = [
            v
            for v in values
            if v["text"]
            and not re.fullmatch(PAGE_ID, v["text"])
            and not re.fullmatch(r"(Page )?\d+ of \d+", v["text"])
        ]
        middle = page.width / 2
        if form == "SA100" and "What makes up your tax return" in text:
            rows, values = tr2_answers(page, values, is_value)
            for box, name, answer in rows:
                yield form, form_page, number, box, name, {"text": answer, "x0": 0, "top": -99}, []
        boxes = box_numbers(
            page.filter(lambda o: o.get("object_type") != "char" or not is_value(o))
        )
        for v in sorted(values, key=lambda v: (v["x0"] >= middle, v["top"], v["x0"])):
            box, wording = describe(v, printed, boxes, middle)
            yield form, form_page, number, box, wording, v, printed


def title_of(row, employment):
    """(title, page shown after it) for the section a row belongs to."""
    form, page = row["form"], row["form_page"]
    if form == "SA102":
        return f"EMPLOYMENT {employment}", ""
    if row["bank"]:
        return "BANK ACCOUNT DETAILS", ""
    if form == "SA100":
        if page == 1:
            return "PERSONAL DETAILS", "SA100 p01"
        if page == 2:
            return "TAX RETURN PAGES", "SA100 p02"
        return "DATA", f"SA100 p{page:02}"
    return TITLES.get(form, form), form


def sectioned(rows):
    """Group rows under titles; each employment starts with its employer."""
    sections, employment, previous = [], 0, None
    for row in rows:
        # A new employment starts on each SA102 page that names an employer.
        if (
            row["form"] == "SA102"
            and row["page"] != previous
            and (employment == 0 or any(r["employer"] for r in rows if r["page"] == row["page"]))
        ):
            employment += 1
        previous = row["page"]
        title = title_of(row, employment)
        if not sections or sections[-1][0][0] != title[0]:
            sections.append((title, []))
        sections[-1][1].append(row)
    return [(t, sorted(r, key=lambda x: not x["employer"])) for t, r in sections]


def print_table(sections, masked=False):
    heading = ["Form/Page/Box", "Item", "Amount", "Source"]
    rows = [r for _, section in sections for r in section]
    # Show "Issue address" on the first line of the address only.
    address_seen = False
    for r in rows:
        if r["cells"][1] == "Address":
            if address_seen:
                r["cells"][1] = ""
            address_seen = True
    if masked:
        for r in rows:
            r["cells"][2] = mask(r["cells"][2])
    right_width = max([len(r["cells"][2]) for r in rows if r["right"]] + [13])
    for r in rows:
        if r["right"]:
            r["cells"][2] = r["cells"][2].rjust(right_width)
    widths = [max(len(row[i]) for row in [heading] + [r["cells"] for r in rows]) for i in range(4)]
    total = sum(widths) + 6

    def line(row):
        print("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip())

    line(heading)
    for (title, page), section in sections:
        suffix = f" ({page})" if page else ""
        print(f"-- {title} ".ljust(total - len(suffix), "-") + suffix)
        for row in section:
            line(row["cells"])


def occurrences(keys):
    """Number repeated keys, so the second "Address" line matches the second."""
    seen = {}
    for key in keys:
        seen[key] = seen.get(key, 0) + 1
        yield key, seen[key]


def merge(a, b):
    """Pair up two lists of (key, value), keeping each list's order where possible."""
    in_a, in_b = dict(a), dict(b)
    order = [key for key, _ in a]
    position = 0
    for key, _ in b:
        if key in in_a:
            position = max(position, order.index(key) + 1)
        else:
            order.insert(position, key)
            position += 1
    return [(key, in_a.get(key), in_b.get(key)) for key in order]


def item_key(row):
    # Digits are ignored because wording can mention the year or another box.
    return row["form"], re.sub(r"\d+", "", row["cells"][1].lower())


def keyed_sections(rows):
    """Sections keyed so that the same employment or topic matches across returns."""
    keys, sections = [], sectioned(rows)
    for (title, _), section in sections:
        if title.startswith("EMPLOYMENT"):
            found = {r["cells"][1]: r["cells"][2].strip().lower() for r in section}
            employer = found.get("Employer PAYE tax reference") or found.get("Employer’s name")
            keys.append(("EMPLOYMENT", employer))
        else:
            keys.append((title, None))
    return list(zip(occurrences(keys), sections, strict=True))


def print_comparison(rows_a, rows_b, masked=False):
    heading = ["Form/Page/Box", "Item", "Return A", "Return B", "Source"]
    table, employment, address_seen = [], 0, False
    for (key, _), a, b in merge(keyed_sections(rows_a), keyed_sections(rows_b)):
        title, page = (a or b)[0]
        if key[0] == "EMPLOYMENT":
            employment += 1
            title = f"EMPLOYMENT {employment}"
        lines = []
        pairs = [
            list(zip(occurrences(map(item_key, x[1])), x[1], strict=True)) if x else []
            for x in (a, b)
        ]
        for _, row_a, row_b in merge(*pairs):
            row = row_a or row_b
            ref, item = row["cells"][:2]
            # Box numbers can move between years: show B's too when it differs.
            if row_a and row_b:
                box_a, box_b = (r["cells"][0].partition("/")[2] for r in (row_a, row_b))
                if box_a != box_b:
                    ref += f" (B: {box_b})"
            if item == "Address":
                item = "" if address_seen else item
                address_seen = True
            values = [r["cells"][2] if r else "-" for r in (row_a, row_b)]
            if masked:
                values = [mask(v) for v in values]
            supplied = any(r and r["cells"][3] for r in (row_a, row_b))
            money = any(r and r["right"] for r in (row_a, row_b))
            lines.append(([ref, item, *values, "Supplied" if supplied else ""], money))
        table.append((title, page, lines))

    right_width = max(
        [len(v) for _, _, lines in table for c, m in lines if m for v in c[2:4]] + [13]
    )
    for _, _, lines in table:
        for cells, money in lines:
            if money:
                cells[2:4] = [v.rjust(right_width) for v in cells[2:4]]
    everything = [heading] + [c for _, _, lines in table for c, _ in lines]
    widths = [max(len(row[i]) for row in everything) for i in range(5)]
    total = sum(widths) + 8

    def line(row):
        print("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip())

    line(heading)
    for title, page, lines in table:
        suffix = f" ({page})" if page else ""
        print(f"-- {title} ".ljust(total - len(suffix), "-") + suffix)
        for cells, _ in lines:
            line(cells)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pdf", help="tax return (Return A)")
    ap.add_argument("pdf_b", nargs="?", help="second return to show alongside (Return B)")
    ap.add_argument(
        "--full",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="show everything (default); --no-full hides personal details",
    )
    ap.add_argument("--fonts", action="store_true", help="list fonts, values masked")
    ap.add_argument("--value-font", default=DEFAULT_VALUE_FONT, help="font name regex")
    ap.add_argument("--mask", action="store_true", help="hide values, so output can be shared")
    args = ap.parse_args()

    if args.fonts:
        with pdfplumber.open(args.pdf) as pdf:
            show_fonts(pdf)
        return
    rows = analyse(args.pdf, args)
    if args.pdf_b:
        rows_b = analyse(args.pdf_b, args)
        print(f"Return A: {args.pdf}\nReturn B: {args.pdf_b}\n")
        print_comparison(rows, rows_b, args.mask)
    else:
        print_table(sectioned(rows), args.mask)


def analyse(path, args):
    """Read one return into a list of rows."""
    with pdfplumber.open(path) as pdf:
        rows, notes, unknown, seen = [], [], set(), set()
        year = None
        for page in pdf.pages:
            found = re.search(r"6 April (\d{4}) to 5 April (\d{4})", page.extract_text() or "")
            if found:
                year = "-".join(found.groups())
                break
        for form, form_page, number, box, label, v, printed in extract(
            pdf, re.compile(args.value_font, re.IGNORECASE)
        ):
            if year and form == "SA100" and not rows:
                rows.append(
                    {
                        "page": number,
                        "form": form,
                        "form_page": form_page,
                        "employer": False,
                        "bank": False,
                        "right": False,
                        "cells": [f"{form}/p{form_page:02}", "Tax year", year, ""],
                    }
                )
            if form == "UNKNOWN":
                unknown.add(number)
            text, key = v["text"], (form, box)
            if form != "SA100" and (
                re.search(REPEATED_HEADER, label, re.IGNORECASE)
                or (not box and re.fullmatch(r"\d{10}", text.replace(" ", "")))
            ):
                continue
            if key in NOTES_BOXES or re.search(NOTES, label, re.IGNORECASE):
                notes.append((form, box, text))  # held for later use
                continue
            if key in HIDE_IF_ZERO and re.fullmatch(r"[0.]+", re.sub(r"[£,\s]", "", text)):
                continue
            if not args.full and re.search(SENSITIVE, label, re.IGNORECASE):
                continue
            if re.search(r"date", label, re.IGNORECASE) and re.fullmatch(r"\d{8}", text):
                text = f"{text[:2]}/{text[2:4]}/{text[4:]}"
            pound = any(
                p["text"].strip().startswith("£")
                and abs(p["top"] - v["top"]) < 8
                and 0 <= v["x0"] - p["x0"] < 150
                for p in printed
            )
            supplied = (
                form in SUPPLIED_FORMS
                or v["top"] == -99
                or any(re.search(s, label, re.IGNORECASE) for s in SUPPLIED_LABELS)
            )
            item = BOX_NAMES.get(key) or (label if v["top"] == -99 else short_name(label))
            who = identity(label, text)
            if who:
                if who in seen:
                    continue
                seen.add(who)
                item = "Name" if who == "Your name" else who
            amount = None if who else as_money(text, pound)
            ref = f"{form}/p{form_page:02}" + (f"/{box}" if box else "")
            rows.append(
                {
                    "page": number,
                    "form": form,
                    "form_page": form_page,
                    "employer": bool(
                        form == "SA102" and re.search(r"employer.s name", label, re.IGNORECASE)
                    ),
                    "bank": form == "SA100" and bool(re.search(BANK, label, re.IGNORECASE)),
                    # Amounts, employment details and TR 2 answers share a right-hand edge.
                    "right": amount is not None
                    or form == "SA102"
                    or (form == "SA100" and form_page == 2),
                    "cells": [ref, item, amount or text, "Supplied" if supplied else ""],
                }
            )
    if unknown:
        print(f"WARNING: {path}: no form code on PDF pages {sorted(unknown)}", file=sys.stderr)
    if not rows:
        sys.exit(f"{path}: no values found. Run with --fonts, then set --value-font.")
    return rows


if __name__ == "__main__":
    main()
