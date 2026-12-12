#!/usr/bin/env python3

"""
extract_capitalone.py

Extract transactions from Capital One UK credit card PDF statements and write
CSV files: one file per UK tax year (6 April to 5 April, by posting date), or
one file holding every row.

Dependencies:
    - pdfplumber

Usage:
    python extractors/extract_capitalone.py PDF_OR_DIR [...] --output-dir OUT
        [--tax-year 2025-2026 ... | --tax-year all] [--prefix CapitalOne]
    python extractors/extract_capitalone.py PDF_OR_DIR [...] --output FILE|-
    python extractors/extract_capitalone.py PDF_OR_DIR [...] --check
    (also: --force, --mask, --newest-first)
Exit status: 0 clean, 1 failed (nothing written), 2 usage, 3 written with
warnings.

Options:
    --output FILE|-    write every row to one CSV ('-' for stdout; messages
                       then go to stderr)
    --output-dir, -o   write CapitalOne-YYYY-YYYY.csv files here (created if
                       needed)
    --tax-year Y-Y|all with --output-dir: write only these years, or 'all'
                       (default: every year that has data). All PDFs are
                       still read and checked.
    --check            validate and report coverage; write nothing
    --force            allow a CSV to be replaced by one with fewer rows
    --prefix           file name prefix (default CapitalOne)
    --mask             mask file names in messages (letters->X, digits->9)
    --newest-first     write rows newest first (default: oldest first)

Output CSV columns:
    statement_date, posting_date, transaction_date, description, credit, debit
Rows are in statement date order, then PDF order. A statement that spans
6 April contributes rows to both tax years.

How credits and debits are told apart:
    The statement prints "Paid in" and "Paid out" column headings above the
    transactions. Each amount is assigned to the heading it sits under, by the
    x position of its right edge. A page with transactions but no headings, or
    an amount that is not under either heading, is an error.

Integrity checks (any failure is an error and nothing is written):
    - every line starting "DD Mon" parses as a transaction;
    - exactly one STATEMENT TOTALS line (Paid in, Paid out), one
      "Previous Balance" line and one "NEW CLOSING BALANCE" line;
    - credits sum to Paid in, debits sum to Paid out;
    - previous balance + paid out - paid in = closing balance;
    - no two statements share a date;
    - statements about a month apart must chain: each closing balance equals
      the next previous balance.

Coverage checks (warnings; the CSV is still written; exit status 3):
    A statement prints its end date but no start date, so a missing statement
    is inferred: statement dates more than GAP_DAYS apart. The balance chain
    is exact evidence (broken chain across a gap means a statement is
    missing) but a missing month with no net movement would still chain, so
    the date gap alone is also reported. The first statement supplied has no
    known start, which is reported, not guessed. Per tax year: coverage that
    starts after 6 April (or whose start is unknown), ends before 5 April, or
    a requested year with no data.

Now transaction_date is filled from any trailing "DD Mon" on a transaction line,
if it is not after the posting date and no more than 45 days before it. The
date is removed from the description. Any stray "on" marker is left in the
description (e.g. "...Abingdonon"). A trailing date outside that range is
left in the description with a warning, and transaction_date stays blank.

Error messages contain file names, page and line numbers, never statement text or amounts.

Licence: Apache License 2.0
"""

import argparse
import csv
import datetime as dt
import io
import os
import re
import stat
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

COLUMNS = ["statement_date", "posting_date", "transaction_date",
           "description", "credit", "debit"]

# An amount's right edge may be this far (PDF points) from its heading's right
# edge. The two columns are about 58 points apart, so the nearest heading is
# unambiguous well inside this.
COLUMN_TOLERANCE = 25.0

# Statements are monthly (21st, once the 24th). Dates further apart than this
# mean a statement is missing.
GAP_DAYS = 40
# Used only to decide which tax year a statement with unknown start belongs to.
ASSUMED_LENGTH_DAYS = 31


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


MONTH_RE = "|".join(k for k in MONTHS if len(k) == 3)
DATED_LINE_RE = re.compile(rf"^\d{{2}}\s+(?:{MONTH_RE})\b")
TRAILING_DATE_RE = re.compile(
    rf"^(?P<head>.*?)\s*(?P<trans>\d{{2}}\s+(?:{MONTH_RE}))\s*$"
)
AMOUNT_RE = re.compile(r"\d[\d,]*\.\d{2}")
TOTALS_RE = re.compile(
    r"^\d{2}\s+[A-Za-z]{3}\s+STATEMENT TOTALS\s+(?P<rest>.*)$"
)
# Case-sensitive on purpose: page 1's summary box has "Previous balance".
OPENING_RE = re.compile(r"^Previous Balance\s+(?P<amt>-?£?\d[\d,]*\.\d{2})$")
CLOSING_RE = re.compile(r"^NEW CLOSING BALANCE\s+(?P<amt>-?£?\d[\d,]*\.\d{2})$")


def warning(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def mask(s):
    """Letters (any alphabet) to X, digits to 9; spacing and punctuation kept."""
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "X", s))


def money(text):
    return Decimal(text.replace(",", ""))


def signed_money(text):
    """Parse '-£99.99', '-99.99', '£99.99' or '99.99' into a Decimal."""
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
            posting_date = parse_partial_date(m.group("posting"), statement_date)

            transaction_date = ""
            description = body
            m2 = TRAILING_DATE_RE.match(body)
            if m2:
                tdate = parse_partial_date(m2.group("trans"), statement_date)
                if tdate <= posting_date and (posting_date - tdate).days <= 45:
                    transaction_date = tdate.isoformat()
                    description = m2.group("head")
                else:
                    warning(f"page {page_no}, line {line_no}: trailing date is "
                            f"not within 45 days before the posting date; "
                            f"left in the description")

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
    """named: [(name, Statement)] sorted by date.

    Returns a list of coverage warnings. Raises StatementError for integrity
    problems: a repeated statement date, or statements about a month apart
    whose balances do not chain (a misread statement, since nothing is
    missing between them).
    """
    warnings = []
    for (a_name, a), (b_name, b) in zip(named, named[1:]):
        if a.date == b.date:
            raise StatementError(
                f"{a_name} and {b_name} have the same statement date"
            )
        days = (b.date - a.date).days
        chained = a.closing == b.opening
        if days > GAP_DAYS:
            how = ("the balance chain is broken, so a statement is missing"
                   if not chained else
                   "the balances chain, so a missing statement had no net "
                   "movement")
            warnings.append(
                f"MISSING COVERAGE: statements dated {a.date:%d %b %Y} and "
                f"{b.date:%d %b %Y} are {days} days apart; {how} "
                f"(inferred from dates: statements print no start date)"
            )
        elif not chained:
            raise StatementError(
                f"{b_name}: previous balance does not equal the closing "
                f"balance of {a_name}, though they are only {days} days "
                f"apart (a statement may be misread)"
            )
    return warnings


def statement_spans(statements):
    """[(statement, start, start_known)] for statements sorted by date.

    The start is the day after the previous statement, when that statement is
    close enough to be the real predecessor. Otherwise it is only estimated.
    """
    spans, prev = [], None
    for s in statements:
        if prev is not None and (s.date - prev.date).days <= GAP_DAYS:
            spans.append((s, prev.date + dt.timedelta(days=1), True))
        else:
            spans.append((s, s.date - dt.timedelta(days=ASSUMED_LENGTH_DAYS), False))
        prev = s
    return spans


def tax_year_bounds(label):
    start = int(label[:4])
    return dt.date(start, 4, 6), dt.date(start + 1, 4, 5)


def year_coverage(statements, label):
    """Warnings about how completely the statements cover one tax year."""
    first, last = tax_year_bounds(label)
    covering = [(s, start, known) for s, start, known in statement_spans(statements)
                if s.date >= first and start <= last]
    if not covering:
        return [f"{label}: no statement covers any of this tax year"]
    warnings = []
    s0, start0, known0 = covering[0]
    if not known0:
        warnings.append(
            f"{label}: start of coverage unknown (the earliest statement, "
            f"{s0.date:%d %b %Y}, has no earlier statement; rows from "
            f"{first:%d %b %Y} may be missing)")
    elif start0 > first:
        warnings.append(f"{label}: coverage starts {start0:%d %b %Y}, after the "
                        f"start of the tax year ({first:%d %b %Y})")
    latest = covering[-1][0]
    if latest.date < last:
        warnings.append(f"{label}: coverage ends {latest.date:%d %b %Y}, before "
                        f"the end of the tax year ({last:%d %b %Y})")
    return warnings


def tax_year(posting_iso):
    """UK tax year (6 April to 5 April) of an ISO date, e.g. '2025-2026'."""
    y, m, d = map(int, posting_iso.split("-"))
    start = y if (m, d) >= (4, 6) else y - 1
    return f"{start}-{start + 1}"


def split_by_tax_year(statements):
    """{tax year: rows}, rows in statement order then PDF order."""
    years = {}
    for s in statements:
        for r in s.rows:
            years.setdefault(tax_year(r["posting_date"]), []).append(r)
    return years


def csv_row(r):
    return [r[c] for c in COLUMNS]


def render_csv(rows, newest_first=False):
    """Rows (oldest first) -> CSV text."""
    ordered = list(reversed(rows)) if newest_first else list(rows)
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    w.writerows(csv_row(r) for r in ordered)
    return buf.getvalue()


def check_writable(path):
    """Refuse to overwrite a file whose owner-write bit is off.

    os.access is no use here (True for root), and os.replace would replace a
    read-only file without complaint, so look at the mode bits directly.
    """
    path = Path(path)
    if path.exists() and not (path.stat().st_mode & stat.S_IWUSR):
        raise PermissionError(f"{path.name} is read-only; not overwriting it")


def count_rows(path):
    """Data rows in an existing CSV (header excluded), or None if no file."""
    path = Path(path)
    if not path.exists():
        return None
    with open(path, newline="", encoding="utf-8") as handle:
        return max(sum(1 for _ in csv.reader(handle)) - 1, 0)


def safe_write(path, text):
    """Write text to path via a temp file in the same directory."""
    path = Path(path)
    check_writable(path)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def check_targets(targets, force, parent_must_exist=True):
    """targets: [(Path, number of rows to write)].

    Returns (problems, existing) where existing maps path -> rows already
    there (None if no file). Nothing is written.
    """
    problems, existing = [], {}
    for path, n in targets:
        if parent_must_exist and not path.parent.is_dir():
            problems.append(f"directory {path.parent.name!r} does not exist")
            continue
        try:
            check_writable(path)
        except PermissionError as exc:
            problems.append(str(exc))
            continue
        existing[path] = count_rows(path)
        if existing[path] is not None and n < existing[path] and not force:
            problems.append(
                f"{path.name} already has {existing[path]} rows and this run "
                f"would write {n}; give every statement, or use --force")
    return problems, existing


def write_outputs(years, output_dir, prefix, wanted, newest_first=False):
    """Write one CSV per tax year. Returns [(path, rows)]."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for ty in sorted(years):
        if wanted is not None and ty not in wanted:
            continue
        path = output_dir / f"{prefix}-{ty}.csv"
        safe_write(path, render_csv(years[ty], newest_first))
        written.append((path, years[ty]))
    return written


def tax_year_arg(text):
    if text == "all":
        return text
    m = re.fullmatch(r"(\d{4})-(\d{4})", text)
    if not m or int(m.group(2)) != int(m.group(1)) + 1:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not 'all' or a tax year like 2025-2026")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Extract Capital One statements to CSV."
    )
    parser.add_argument("inputs", nargs="+", metavar="PDF_OR_DIR",
                        help="statement PDFs and/or directories (*.pdf, not recursive)")
    parser.add_argument("--output", metavar="FILE",
                        help="write every row to this one CSV ('-' for stdout)")
    parser.add_argument("--output-dir", "-o", type=Path,
                        help="write one CSV per tax year into this directory")
    parser.add_argument("--prefix", default="CapitalOne",
                        help="output file name prefix (default: CapitalOne)")
    parser.add_argument("--tax-year", action="append", type=tax_year_arg,
                        metavar="YYYY-YYYY|all",
                        help="with --output-dir: write only these tax years, or "
                             "'all' (default: every year that has data)")
    parser.add_argument("--check", action="store_true",
                        help="validate and report coverage; write nothing")
    parser.add_argument("--force", action="store_true",
                        help="allow a CSV to be replaced by one with fewer rows")
    parser.add_argument("--mask", action="store_true",
                        help="mask file names in messages (letters->X, digits->9)")
    parser.add_argument("--newest-first", action="store_true",
                        help="write rows newest first (default: oldest first)")
    args = parser.parse_args(argv)

    if args.output and args.output_dir:
        parser.error("use either --output or --output-dir, not both")
    if args.tax_year and not args.output_dir:
        parser.error("--tax-year needs --output-dir")
    if not (args.output or args.output_dir or args.check):
        parser.error("give --output FILE (or -), --output-dir DIR, or --check")

    msg = sys.stderr if args.output == "-" else sys.stdout  # stdout kept for CSV

    def say(text=""):
        print(text, file=msg)

    def shown(s):
        return mask(s) if args.mask else s

    errors, paths = [], []
    for item in args.inputs:
        p = Path(item)
        if p.is_dir():
            found = sorted(p.glob("*.pdf"))
            if not found:
                errors.append(f"{shown(p.name)}: no PDF files in directory")
            paths.extend(found)
        elif p.is_file():
            paths.append(p)
        else:
            errors.append(f"{shown(p.name)}: not found")

    if not paths and not errors:
        print("ERROR: no PDF files found", file=sys.stderr)
        return 2

    results = []
    for number, path in enumerate(paths, start=1):
        name = shown(path.name)
        try:
            st = extract_transactions(path)
        except StatementError as e:
            errors.append(f"{name}: {e}")
            continue
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}")
            continue
        results.append((name, st))
        say(f"[{number}] {name}: statement {st.date:%d %b %Y}, "
            f"{len(st.rows)} transactions, OK")

    results.sort(key=lambda r: r[1].date)

    warnings = []
    if not errors:
        try:
            warnings.extend(check_chain(results))
        except StatementError as e:
            errors.append(str(e))

    if errors:
        say(f"\nErrors ({len(errors)}):")
        for e in errors:
            say(f"  ERROR: {e}")
        say("\nNothing was written because errors were found.")
        return 1

    statements = [s for _, s in results]
    all_rows = [r for s in statements for r in s.rows]
    say(f"\nCoverage: statements dated {statements[0].date:%d %b %Y} to "
        f"{statements[-1].date:%d %b %Y}, {len(statements)} statements, "
        f"{len(all_rows)} transactions; the start of the first statement is "
        f"unknown")

    years = split_by_tax_year(statements)
    planned = []                                   # tax years to write
    if args.output_dir or (args.check and not args.output):
        asked = args.tax_year or ["all"]
        wanted = sorted(years) if "all" in asked else sorted(set(asked))
        for year in wanted:
            if year not in years:
                warnings.append(f"{year}: no transactions; no file written")
                continue
            warnings.extend(year_coverage(statements, year))
            planned.append(year)
    elif args.output and not all_rows:
        warnings.append("no transactions in any statement; no file written")

    for w in warnings:
        say(f"WARNING: {w}")

    if args.check:
        say("\n--check: nothing written.")
        return 3 if warnings else 0

    if args.output_dir:
        targets = [(args.output_dir / f"{args.prefix}-{y}.csv", len(years[y]))
                   for y in planned]
        problems, existing = check_targets(targets, args.force,
                                           parent_must_exist=False)
    elif args.output and args.output != "-" and all_rows:
        targets = [(Path(args.output), len(all_rows))]
        problems, existing = check_targets(targets, args.force)
    else:
        problems, existing = [], {}
    if problems:
        say(f"\nErrors ({len(problems)}):")
        for p in problems:
            say(f"  ERROR: {p}")
        say("\nNothing was written.")
        return 1

    say()
    if args.output_dir:
        written = write_outputs(years, args.output_dir, args.prefix,
                                set(planned), args.newest_first)
        for path, rows in written:
            dates = [r["posting_date"] for r in rows]
            old = existing.get(path)
            note = f" (replaced a file of {old} rows)" if old is not None else ""
            say(f"{path.name}: {len(rows)} rows, posting dates "
                f"{min(dates)} to {max(dates)}{note}")
    elif args.output and all_rows:
        text = render_csv(all_rows, args.newest_first)
        if args.output == "-":
            sys.stdout.write(text)
            say(f"stdout: {len(all_rows)} rows")
        else:
            safe_write(args.output, text)
            old = existing.get(Path(args.output))
            note = f" (replaced a file of {old} rows)" if old is not None else ""
            say(f"{Path(args.output).name}: {len(all_rows)} rows{note}")
    return 3 if warnings else 0


if __name__ == "__main__":
    sys.exit(main())
