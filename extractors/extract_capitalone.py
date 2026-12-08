#!/usr/bin/env python3

"""
extract_capitalone.py

Extract transactions from Capital One UK credit card PDF statements and write
one CSV to stdout.

Dependencies:
    - pdfplumber

Usage:
    python extractors/extract_capitalone.py statement.pdf [...] > output.csv

Output CSV columns:
    statement_date, posting_date, transaction_date, description, credit, debit

How credits and debits are told apart:
    The statement prints "Paid in" and "Paid out" column headings above the
    transactions. Each amount is assigned to the heading it sits under, by the
    x position of its right edge. A page with transactions but no headings, or
    an amount that is not under either heading, is an error.

What is checked, per statement (any failure is an error):
    - every line starting "DD Mon" parses as a transaction;
    - exactly one STATEMENT TOTALS line (Paid in, Paid out), one
      "Previous Balance" line and one "NEW CLOSING BALANCE" line;
    - credits sum to Paid in, debits sum to Paid out;
    - previous balance + paid out - paid in = closing balance.
    Across statements (sorted by statement date): each closing balance equals
    the next statement's previous balance.

If anything fails, no CSV is written and the exit status is 1. Error messages
contain file names, page and line numbers, never statement text or amounts.

Licence: Apache License 2.0
"""

import argparse
import csv
import datetime as dt
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import pdfplumber

MONTHS = {
    "Jan": 1, "January": 1,
    "Feb": 2, "February": 2,
    "Mar": 3, "March": 3,
    "Apr": 4, "April": 4,
    "May": 5,
    "Jun": 6, "June": 6,
    "Jul": 7, "July": 7,
    "Aug": 8, "August": 8,
    "Sep": 9, "September": 9,
    "Oct": 10, "October": 10,
    "Nov": 11, "November": 11,
    "Dec": 12, "December": 12,
}

# An amount's right edge may be this far (PDF points) from its heading's right
# edge. The two columns are about 58 points apart, so the nearest heading is
# unambiguous well inside this.
COLUMN_TOLERANCE = 25.0


class StatementError(ValueError):
    """A problem with a statement. Messages never contain statement text."""


class Line(NamedTuple):
    text: str
    x1: float                      # right edge of the line


class Page(NamedTuple):
    lines: list
    paid_in_x: float | None = None   # right edge of the "Paid in" heading
    paid_out_x: float | None = None  # right edge of the "Paid out" heading


class Statement(NamedTuple):
    date: dt.date
    rows: list
    paid_in: Decimal | None
    paid_out: Decimal | None
    opening: Decimal | None
    closing: Decimal | None


STATEMENT_RE = re.compile(
    r"Statement date\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{2})"
)

TRANSACTION_RE = re.compile(
    r"""
    ^
    (?P<posting>\d{2}\s+[A-Za-z]{3})
    \s+
    (?P<body>.+)
    \s+
    (?P<amount>\d[\d,]*\.\d{2})
    $
    """,
    re.VERBOSE,
)

ON_DATE_RE = re.compile(
    r"""
    ^
    (?P<description>.*?)
    \s+on\s+
    (?P<trans>\d{2}\s+[A-Za-z]{3})
    $
    """,
    re.VERBOSE,
)

MONTH_RE = "|".join(k for k in MONTHS if len(k) == 3)
DATED_LINE_RE = re.compile(rf"^\d{{2}}\s+(?:{MONTH_RE})\b")
AMOUNT_RE = re.compile(r"\d[\d,]*\.\d{2}")
TOTALS_RE = re.compile(
    r"^\d{2}\s+[A-Za-z]{3}\s+STATEMENT TOTALS\s+(?P<rest>.*)$"
)

OPENING_RE = re.compile(r"^Previous Balance\s+(?P<amt>-?£?\d[\d,]*\.\d{2})$")
CLOSING_RE = re.compile(r"^NEW CLOSING BALANCE\s+(?P<amt>-?£?\d[\d,]*\.\d{2})$")

def warning(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def money(text):
    return Decimal(text.replace(",", ""))

def signed_money(text):
    negative = text.startswith("-")
    value = money(text.lstrip("-").lstrip("£"))
    return -value if negative else value

def parse_statement_date(text):
    m = STATEMENT_RE.search(text)
    if m:
        month = MONTHS.get(m.group(2).capitalize())
        if month is None:
            raise StatementError("unknown month in the statement date")
        return dt.date(2000 + int(m.group(3)), month, int(m.group(1)))

    m = re.search(r"Available to spend as at (\d{2})/(\d{2})/(\d{2})", text)
    if m:
        return dt.date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))

    m = re.search(r"as at (\d{2})/(\d{2})/(\d{2})", text)
    if m:
        return dt.date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))

    raise StatementError("cannot locate statement date")


def parse_partial_date(text, statement_date):
    day_s, month_s = text.split()
    month = MONTHS.get(month_s)
    if month is None:
        raise StatementError("unknown month in a transaction date")

    year = statement_date.year
    # A January statement may contain December transactions.
    if month > statement_date.month:
        year -= 1

    return dt.date(year, month, int(day_s))


def column_of(page, x1, page_no, line_no):
    """'credit' if the amount is under 'Paid in', 'debit' if under 'Paid out'."""
    if page.paid_in_x is None or page.paid_out_x is None:
        raise StatementError(
            f"page {page_no}: has transactions but no 'Paid in / Paid out' "
            f"heading was found"
        )
    d_in = abs(x1 - page.paid_in_x)
    d_out = abs(x1 - page.paid_out_x)
    if min(d_in, d_out) > COLUMN_TOLERANCE:
        raise StatementError(
            f"page {page_no}, line {line_no}: amount ends at x={x1:.0f}, "
            f"not under a column heading (Paid in {page.paid_in_x:.0f}, "
            f"Paid out {page.paid_out_x:.0f})"
        )
    return "credit" if d_in < d_out else "debit"


def page_from_pdf(page):
    """Build a Page (lines with right edges, heading positions) from pdfplumber."""
    lines = [Line(ln["text"], float(ln["x1"])) for ln in page.extract_text_lines()]

    paid_in_x = paid_out_x = None
    words = page.extract_words()
    for a, b, c, d in zip(words, words[1:], words[2:], words[3:]):
        if ([w["text"].lower() for w in (a, b, c, d)] == ["paid", "in", "paid", "out"]
                and abs(a["top"] - d["top"]) < 3):
            paid_in_x, paid_out_x = float(b["x1"]), float(d["x1"])
            break
    return Page(lines, paid_in_x, paid_out_x)


def extract_transactions(pdf_file):
    with pdfplumber.open(pdf_file) as pdf:
        pages = [page_from_pdf(p) for p in pdf.pages]
    return parse_pages(pages)


def parse_pages(pages, strict=True):
    """Parse a statement from its Pages and return a Statement.

    With strict=False the totals and balance lines are not required or
    checked (for small tests); transactions are still classified by column.
    """
    rows = []
    totals, opening, closing = [], [], []
    statement_date = None

    for page_no, page in enumerate(pages, 1):
        if not page.lines:
            continue

        if statement_date is None:
            statement_date = parse_statement_date(
                "\n".join(ln.text for ln in page.lines)
            )

        for line_no, ln in enumerate(page.lines, 1):
            text = ln.text.strip()

            t = TOTALS_RE.match(text)
            if t:
                totals.append([money(a) for a in AMOUNT_RE.findall(t.group("rest"))])
                continue

            o = OPENING_RE.match(text)
            if o:
                opening.append(signed_money(o.group("amt")))
                continue
            c = CLOSING_RE.match(text)
            if c:
                closing.append(signed_money(c.group("amt")))
                continue
            
            if not DATED_LINE_RE.match(text):
                continue

            m = TRANSACTION_RE.match(text)
            if not m:
                raise StatementError(
                    f"page {page_no}, line {line_no}: starts like a "
                    f"transaction but cannot be parsed"
                )

            column = column_of(page, ln.x1, page_no, line_no)

            body = m.group("body")
            transaction_date = ""
            m2 = ON_DATE_RE.match(body)
            if m2:
                description = m2.group("description")
                transaction_date = parse_partial_date(
                    m2.group("trans"), statement_date
                ).isoformat()
            else:
                description = body

            posting_date = parse_partial_date(m.group("posting"), statement_date)
            amount = f"{money(m.group('amount')):.2f}"

            rows.append(
                {
                    "statement_date": statement_date,
                    "posting_date": posting_date.isoformat(),
                    "transaction_date": transaction_date,
                    "description": description,
                    "credit": amount if column == "credit" else "",
                    "debit": amount if column == "debit" else "",
                }
            )

    if statement_date is None:
        raise StatementError("no statement date found")

    if not strict:
        return Statement(statement_date, rows, None, None, None, None)

    if len(totals) != 1 or len(totals[0]) != 2:
        raise StatementError(
            f"expected one STATEMENT TOTALS line with two amounts, found "
            f"{len(totals)} line(s) with {[len(t) for t in totals]} amount(s)"
        )
    if len(opening) != 1:
        raise StatementError(
            f"expected one Previous Balance line, found {len(opening)}"
        )
    if len(closing) != 1:
        raise StatementError(
            f"expected one NEW CLOSING BALANCE line, found {len(closing)}"
        )

    paid_in, paid_out = totals[0]          # printed in this order
    statement = Statement(
        statement_date, rows, paid_in, paid_out, opening[0], closing[0]
    )
    check_totals(statement)
    check_balance(statement)
    return statement


def check_totals(s):
    credits = sum((money(r["credit"]) for r in s.rows if r["credit"]), Decimal(0))
    debits = sum((money(r["debit"]) for r in s.rows if r["debit"]), Decimal(0))
    n_credit = sum(1 for r in s.rows if r["credit"])
    n_debit = len(s.rows) - n_credit
    if credits != s.paid_in:
        raise StatementError(
            f"credits do not add up to the Paid in total "
            f"({n_credit} credit rows, {n_debit} debit rows)"
        )
    if debits != s.paid_out:
        raise StatementError(
            f"debits do not add up to the Paid out total "
            f"({n_credit} credit rows, {n_debit} debit rows)"
        )


def check_balance(s):
    if s.opening + s.paid_out - s.paid_in != s.closing:
        raise StatementError(
            "previous balance + paid out - paid in does not equal the "
            "closing balance"
        )


def check_chain(named):
    """named: [(name, Statement)] sorted by date. Each closing = next opening."""
    for (a_name, a), (b_name, b) in zip(named, named[1:]):
        if a.closing != b.opening:
            raise StatementError(
                f"{b_name}: previous balance does not equal the closing "
                f"balance of {a_name} (a statement may be missing)"
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pdfs", nargs="+", help="Capital One statement PDFs")
    args = parser.parse_args()

    results, failed = [], False
    for filename in args.pdfs:
        path = Path(filename)
        try:
            results.append((path.name, extract_transactions(path)))
        except StatementError as e:
            warning(f"{path.name}: {e}")
            failed = True
        except Exception as e:
            warning(f"{path.name}: {type(e).__name__}")
            failed = True

    results.sort(key=lambda r: r[1].date)

    if not failed:
        try:
            check_chain(results)
        except StatementError as e:
            warning(str(e))
            failed = True

    if failed:
        print("ERROR: no output written", file=sys.stderr)
        return 1

    writer = csv.writer(sys.stdout)
    writer.writerow(
        ["statement_date", "posting_date", "transaction_date",
         "description", "credit", "debit"]
    )
    n = 0
    for _, s in results:
        for r in s.rows:
            writer.writerow(
                [r["statement_date"], r["posting_date"], r["transaction_date"],
                 r["description"], r["credit"], r["debit"]]
            )
            n += 1
    print(f"{len(results)} statements, {n} rows", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
