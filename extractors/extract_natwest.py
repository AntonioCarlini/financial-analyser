#!/usr/bin/env python3
"""Turn NatWest statement PDFs into one CSV per UK tax year.

Standalone: depends only on the standard library and pdfplumber, not on the rest
of the repo (like extract_capitalone.py).

Usage:
    python extract_natwest.py PDF|DIR [...] --output FILE|-          # one series
    python extract_natwest.py PDF|DIR [...] --output-dir OUT         # all tax years
        [--tax-year 2025-2026 ... | --tax-year all] [--prefix NatWest]
    python extract_natwest.py PDF|DIR [...] --check                  # report only
    (also: --force, --mask, --oldest-first)
Exit status: 0 clean, 1 failed (nothing written), 2 usage, 3 written with warnings.

All the PDFs for ONE account must be given together (the monthly statements are
chained by balance, and a statement that straddles 6 April feeds two tax years).
Directories are searched (not recursively) for *.pdf.  Files are processed in
name order.  Output is cleartext by default; with --mask, file names and any quoted
statement text are masked (letters -> X, digits -> 9) so it can be pasted safely.

Parser messages never include account numbers, sort codes or amounts.  In
cleartext mode the file name and any quoted description prefix are shown as
printed, so use --mask before pasting output anywhere.

Writes OUT/<prefix>_<YYYY-YYYY>.csv in the Lloyds column layout, newest first
(the order the analyser's verification expects).  Nothing is written if any
check fails.  Partial years are normal: a CSV holds whatever statements exist.

Requires: pip install pdfplumber

Layers inside this file, kept apart so the logic can be unit-tested without a PDF
(tests/extractors/test_natwest_extract.py imports this file):

  parse_statement(pages)  one statement, as a list of page texts -> Statement
  combine(statements)     many statements for one account -> checked Ledger
  write_csv(...)          rows for one tax year -> CSV in the Lloyds column layout
  read_pages / main       PDF reading (pdfplumber) and the command line

Design rules: strict first.  Anything unexpected is an error, never silently
skipped.  Error messages never contain account numbers, sort codes, names or
amounts.

What a statement is assumed to look like (from masked samples):
  * every page starts with an "Account No / Sort Code / Page No" line pair; the
    second line carries "<8 digits> <NN-NN -NN> <n> of <m>";
  * exactly one page has the table header "Date Description Paid In(£)
    Withdrawn(£) Balance(£)", and the summary (Period Covered, Previous Balance,
    Paid In, Withdrawn, New Balance) is somewhere in the document;
  * the table starts with "<DD MON YYYY> BROUGHT FORWARD <balance>";
  * a transaction is an optional "DD MON" (omitted when the date repeats), then
    description text over one or more lines, ending with "<amount> <balance>";
  * everything after the last transaction on the table page is boilerplate.

Checks, in three layers:
  * per row: each amount equals the change in the printed running balance (this
    also decides credit or debit);
  * per statement: credits and debits sum to the printed Paid In and Withdrawn,
    BROUGHT FORWARD equals Previous Balance, the last balance equals New Balance;
  * across statements: each closing balance equals the next opening balance.
"""

import argparse
import csv
import io
import os
import re
import stat
import sys
import traceback
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

# Leading phrase of a transaction description, as printed by NatWest.  Only
# phrases seen in real statements belong here; an unknown phrase is an error so
# that new vocabulary is noticed.
KNOWN_TYPES = ("OnLine Transaction", "Automated Credit", "Interest")

MONTHS = {
    m: i
    for i, m in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
         "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"),
        start=1,
    )
}
_MON = "|".join(MONTHS)
_MONEY = r"\d{1,3}(?:,\d{3})*\.\d{2}"

# Interest rows read "Interest <DDMON> GRS <account number>", e.g.
# "Interest 27FEB GRS 12345678".  GRS is gross (no tax deducted).  The 8 digits
# are this account's own number, and we insist on it: an interest line quoting
# any other number is rejected rather than trusted.  Once checked, the number is
# dropped from the description (it is already in the Account Number column), so
# the stored description is just "<DDMON> GRS".
INTEREST_RE = re.compile(rf"^(\d{{2}})({_MON}) GRS (\d{{8}})$")

HEADER_RE = re.compile(
    r"^\s*Date\s+Description\s+Paid In\(£\)\s+Withdrawn\(£\)\s+Balance\(£\)\s*$"
)
ID_RE = re.compile(
    r"(?<!\d)(\d{8})\s+(\d{2})-(\d{2})\s*-(\d{2})\s+(\d+)\s+of\s+(\d+)\b"
)
PERIOD_RE = re.compile(
    rf"Period Covered\s+(\d{{1,2}})\s+({_MON})\s+(\d{{4}})"
    rf"\s+to\s+(\d{{1,2}})\s+({_MON})\s+(\d{{4}})"
)
BF_RE = re.compile(
    rf"^(\d{{1,2}})\s+({_MON})\s+(\d{{4}})\s+BROUGHT FORWARD\s+({_MONEY})(\s*OD)?\s*$"
)
DATE_RE = re.compile(rf"^(\d{{1,2}})\s+({_MON})\b\s*(.*)$")
TAIL_RE = re.compile(rf"(?<![\d,.])({_MONEY})\s+({_MONEY})(\s*OD)?\s*$")


def _summary_re(label):
    return re.compile(rf"(?<!\w){label}\s+£\s*({_MONEY})(\s*OD)?(?![\d,])")


SUMMARY_RES = {
    "previous": _summary_re("Previous Balance"),
    "paid_in": _summary_re("Paid In"),
    "withdrawn": _summary_re("Withdrawn"),
    "new": _summary_re("New Balance"),
}

CSV_COLUMNS = [
    "Transaction Date",
    "Transaction Type",
    "Transaction Description",
    "Sort Code",
    "Account Number",
    "Debit Amount",
    "Credit Amount",
    "Balance",
]


class StatementError(Exception):
    """One or more problems; .errors holds the messages (all already masked)."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True)
class Row:
    date: date
    tx_type: str
    description: str
    debit: Decimal
    credit: Decimal
    balance: Decimal


@dataclass
class Statement:
    sort_code: str          # NN-NN-NN
    account_number: str
    period_start: date
    period_end: date
    opening_balance: Decimal
    closing_balance: Decimal
    paid_in: Decimal
    withdrawn: Decimal
    rows: list              # Row, oldest first (statement order)


@dataclass
class Ledger:
    sort_code: str
    account_number: str
    statements: list        # Statement, sorted by period
    rows: list              # Row, oldest first
    warnings: list
    gaps: list = field(default_factory=list)   # (first missing day, last missing day)

def mask(text):
    """Letters (any alphabet) -> X, digits -> 9.  Safe to print."""
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "X", text))


def _money(text, od=None):
    value = Decimal(text.replace(",", ""))
    return -value if od else value


def _squash(text):
    return re.sub(r"\s+", " ", text).strip()


def infer_date(day, month_name, start, end):
    """Year-less 'DD MON' -> the date inside [start, end], or None."""
    month = MONTHS[month_name]
    found = []
    for year in sorted({start.year, end.year}):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if start <= d <= end:
            found.append(d)
    return found[0] if len(found) == 1 else None


def _split_type(text):
    for phrase in sorted(KNOWN_TYPES, key=len, reverse=True):
        if text.upper() == phrase.upper():
            return phrase, ""
        if text.upper().startswith(phrase.upper() + " "):
            return phrase, text[len(phrase):].strip()
    return None, text


def parse_statement(pages, mask_quotes=True):
    """Parse one statement given as a list of page texts.  Raises StatementError.

    Error messages never contain account details or amounts.  The only text ever
    quoted is the start of an unrecognised transaction description: masked by
    default (mask_quotes=True), or in clear when mask_quotes=False.
    """
    errors = []
    err = errors.append

    if not pages:
        raise StatementError(["PDF has no pages"])

    # --- page headers: identity, numbering -----------------------------------
    ids = []
    for number, text in enumerate(pages, start=1):
        found = list(ID_RE.finditer(text))
        if len(found) != 1:
            err(f"page {number}: expected one account/page header line, "
                f"found {len(found)}")
            continue
        m = found[0]
        ids.append((number, m.group(1), f"{m.group(2)}-{m.group(3)}-{m.group(4)}",
                    int(m.group(5)), int(m.group(6))))
    if not ids:
        raise StatementError(errors)
    if len({(i[1], i[2]) for i in ids}) != 1:
        err("account details differ between pages")
    for number, _acct, _sort, n, total in ids:
        if n != number or total != len(pages):
            err(f"page {number}: page numbering ('{n} of {total}') does not "
                f"match a PDF of {len(pages)} pages")
    account_number, sort_code = ids[0][1], ids[0][2]

    # --- which page holds the table ------------------------------------------
    table_pages = [
        i for i, text in enumerate(pages)
        if any(HEADER_RE.match(line) for line in text.splitlines())
    ]
    if not table_pages:
        raise StatementError(errors + ["no transaction table header found"])
    if len(table_pages) > 1:
        raise StatementError(errors + [
            "more than one page has a transaction table (not supported yet)"])
    table_index = table_pages[0]

    # Boilerplate pages must not contain anything that looks like transactions.
    for i, text in enumerate(pages):
        if i == table_index:
            continue
        for line in text.splitlines():
            if TAIL_RE.search(line.rstrip()) or BF_RE.match(line.strip()):
                err(f"page {i + 1}: has no table header but contains a line "
                    f"that looks like a transaction")
                break

    # --- summary --------------------------------------------------------------
    whole = "\n".join(pages)
    periods = PERIOD_RE.findall(whole)
    if len(periods) != 1:
        raise StatementError(errors + [
            f"expected one 'Period Covered' line, found {len(periods)}"])
    d1, m1, y1, d2, m2, y2 = periods[0]
    try:
        period_start = date(int(y1), MONTHS[m1], int(d1))
        period_end = date(int(y2), MONTHS[m2], int(d2))
    except ValueError:
        raise StatementError(errors + ["invalid date in 'Period Covered'"])
    if period_end < period_start:
        raise StatementError(errors + ["'Period Covered' ends before it starts"])

    summary = {}
    for key, regex in SUMMARY_RES.items():
        found = regex.findall(whole)
        if len(found) != 1:
            err(f"expected one '{key}' summary figure, found {len(found)}")
        else:
            summary[key] = _money(*found[0])
    if len(summary) != 4:
        raise StatementError(errors)

    # --- the table ------------------------------------------------------------
    lines = pages[table_index].splitlines()
    header_at = next(i for i, ln in enumerate(lines) if HEADER_RE.match(ln))
    header_indent = len(lines[header_at]) - len(lines[header_at].lstrip())

    errors_before_table = len(errors)

    rows = []
    opening = None
    bf_date = None
    prev_balance = None
    last_date = None
    pending = []
    pending_date = None

    for raw in lines[header_at + 1:]:
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        s = raw.strip()

        if opening is None:
            m = BF_RE.match(s)
            if not m:
                raise StatementError(errors + [
                    "table does not start with a BROUGHT FORWARD line"])
            try:
                bf_date = date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
            except ValueError:
                raise StatementError(errors + ["invalid BROUGHT FORWARD date"])
            opening = _money(m.group(4), m.group(5))
            prev_balance = opening
            continue

        if BF_RE.match(s):
            err("unexpected second BROUGHT FORWARD line")
            continue

        n = len(rows) + 1
        dated = DATE_RE.match(s) if indent <= header_indent + 2 else None
        if dated:
            if pending:
                err(f"row {n}: transaction text with no balance before the "
                    f"next dated line")
                pending = []
            pending_date = infer_date(int(dated.group(1)), dated.group(2),
                                      period_start, period_end)
            if pending_date is None:
                err(f"row {n}: date is not inside the statement period")
            text = dated.group(3)
            pending = [text]
        else:
            if not pending:
                pending_date = last_date
                if last_date is None:
                    err(f"row {n}: first transaction has no date")
            pending.append(s)
            text = s

        tail = TAIL_RE.search(text)
        if not tail:
            continue

        amount = _money(tail.group(1))
        balance = _money(tail.group(2), tail.group(3))
        pending[-1] = text[:tail.start()]
        full = _squash(" ".join(p for p in pending if p.strip()))
        row_date = pending_date
        pending = []

        delta = balance - prev_balance
        prev_balance = balance      # printed balance is the reference, so one
        if amount == 0:             # bad row does not cascade into the next
            err(f"row {n}: zero amount")
            continue
        if delta == amount:
            debit, credit = Decimal("0"), amount
        elif delta == -amount:
            debit, credit = amount, Decimal("0")
        else:
            err(f"row {n}: amount does not match the change in balance")
            continue

        tx_type, description = _split_type(full)
        if tx_type is None:
            shown = mask(full[:20]) if mask_quotes else full[:30]
            err(f"row {n}: unrecognised transaction type (starts '{shown}')")
            tx_type = ""
        elif tx_type == "Interest":
            m = INTEREST_RE.match(description)
            if m and m.group(3) == account_number:
                description = f"{m.group(1)}{m.group(2)} GRS"
            else:
                err(f"row {n}: Interest description is not "
                    f"'<DDMON> GRS <this account's number>'")
        if row_date is None:
            continue
        if last_date is not None and row_date < last_date:
            err(f"row {n}: date goes backwards")
        last_date = row_date
        rows.append(Row(row_date, tx_type, description, debit, credit, balance))

    if opening is None:
        raise StatementError(errors + ["table has no BROUGHT FORWARD line"])

    if pending and prev_balance != summary["new"]:
        err("table ends with text that is not a complete transaction")

    # True only if nothing went wrong while reading the table itself.  The
    # reconciliation errors below are added after this point, so they do not
    # suppress the Paid In / Withdrawn check.
    table_ok = len(errors) == errors_before_table

    # --- reconciliation against the summary ----------------------------------
    if bf_date != period_start:
        err("BROUGHT FORWARD date is not the start of the period")
    if opening != summary["previous"]:
        err("BROUGHT FORWARD balance differs from Previous Balance")
    if prev_balance != summary["new"]:
        err("final balance differs from New Balance")
    if table_ok:
        if sum((r.credit for r in rows), Decimal("0")) != summary["paid_in"]:
            err("sum of credits differs from Paid In")
        if sum((r.debit for r in rows), Decimal("0")) != summary["withdrawn"]:
            err("sum of debits differs from Withdrawn")

    if errors:
        raise StatementError(errors)

    return Statement(sort_code, account_number, period_start, period_end,
                     opening, summary["new"], summary["paid_in"],
                     summary["withdrawn"], rows)

def combine(statements):
    """Check a set of statements belongs together; return a Ledger.

    Errors (integrity): more than one account, overlapping or repeated periods,
    and contiguous periods whose balances do not chain.
    Warnings (coverage): days between periods that no statement covers.
    """
    errors, warnings, gaps = [], [], []
    if not statements:
        raise StatementError(["no statements"])

    if len({(s.sort_code, s.account_number) for s in statements}) != 1:
        raise StatementError(["statements are for more than one account; "
                              "process each account separately"])

    ordered = sorted(statements, key=lambda s: (s.period_start, s.period_end))
    for a, b in zip(ordered, ordered[1:]):
        label = (f"{a.period_start:%d %b %Y}-{a.period_end:%d %b %Y} and "
                 f"{b.period_start:%d %b %Y}-{b.period_end:%d %b %Y}")
        if b.period_start <= a.period_end:
            errors.append(f"statement periods overlap or repeat ({label})")
            continue
        missing = (b.period_start - a.period_end).days - 1
        if missing > 0:
            first = a.period_end + timedelta(days=1)
            last = b.period_start - timedelta(days=1)
            gaps.append((first, last))
            warnings.append(
                f"MISSING COVERAGE: no statement for {first:%d %b %Y} to "
                f"{last:%d %b %Y} ({missing} days), between {label}")
        elif a.closing_balance != b.opening_balance:
            errors.append(f"balance chain broken between contiguous "
                          f"statements {label}")
    if errors:
        raise StatementError(errors)

    rows = [r for s in ordered for r in s.rows]
    return Ledger(ordered[0].sort_code, ordered[0].account_number,
                  ordered, rows, warnings, gaps)

def tax_year_label(d):
    start = d.year if (d.month, d.day) >= (4, 6) else d.year - 1
    return f"{start}-{start + 1}"


def rows_by_tax_year(rows):
    """Chronological rows -> {'2025-2026': [Row, ...]} (order kept)."""
    years = {}
    for row in rows:
        years.setdefault(tax_year_label(row.date), []).append(row)
    return years


def _write_rows(handle, sort_code, account_number, rows, newest_first):
    ordered = list(reversed(rows)) if newest_first else list(rows)
    writer = csv.writer(handle)
    writer.writerow(CSV_COLUMNS)
    for r in ordered:
        writer.writerow([
            r.date.strftime("%d/%m/%Y"),
            r.tx_type,
            r.description,
            sort_code,
            account_number,
            f"{r.debit:.2f}" if r.debit else "",
            f"{r.credit:.2f}" if r.credit else "",
            f"{r.balance:.2f}",
        ])


def render_csv(sort_code, account_number, rows, newest_first=True):
    """Rows (given oldest first) -> CSV text in the Lloyds column layout."""
    buf = io.StringIO(newline="")
    _write_rows(buf, sort_code, account_number, rows, newest_first)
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


def write_csv(path, sort_code, account_number, rows, newest_first=True):
    """Write rows (given oldest first) in the Lloyds column layout."""
    safe_write(path, render_csv(sort_code, account_number, rows, newest_first))


def tax_year_bounds(label):
    start = int(label[:4])
    return date(start, 4, 6), date(start + 1, 4, 5)


def year_coverage(ledger, label):
    """Warnings about how completely the statements cover one tax year."""
    first, last = tax_year_bounds(label)
    covering = [s for s in ledger.statements
                if s.period_end >= first and s.period_start <= last]
    if not covering:
        return [f"{label}: no statement covers any of this tax year"]
    warnings = []
    starts = min(s.period_start for s in covering)
    ends = max(s.period_end for s in covering)
    if starts > first:
        warnings.append(f"{label}: coverage starts {starts:%d %b %Y}, after the "
                        f"start of the tax year ({first:%d %b %Y})")
    if ends < last:
        warnings.append(f"{label}: coverage ends {ends:%d %b %Y}, before the "
                        f"end of the tax year ({last:%d %b %Y})")
    return warnings


def _tax_year_arg(text):
    if text == "all":
        return text
    m = re.fullmatch(r"(\d{4})-(\d{4})", text)
    if not m or int(m.group(2)) != int(m.group(1)) + 1:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not 'all' or a tax year like 2025-2026")
    return text


def read_pages(path):
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        return [page.extract_text(layout=True) or "" for page in pdf.pages]


def collect_pdfs(inputs, show):
    found = []
    for item in inputs:
        p = Path(item)
        if p.is_dir():
            found.extend(sorted(p.glob("*.pdf")))
        elif p.is_file():
            found.append(p)
        else:
            raise SystemExit(f"ERROR: not a file or directory: {show(item)}")
    seen, unique = set(), []
    for p in sorted(found, key=lambda x: x.name):
        key = p.resolve()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("inputs", nargs="+", help="PDF files and/or directories of PDFs")
    ap.add_argument("--output", metavar="FILE",
                    help="write every row to this one CSV ('-' for stdout)")
    ap.add_argument("--output-dir", "-o", type=Path,
                    help="write one CSV per tax year into this directory")
    ap.add_argument("--prefix", default="NatWest", help="CSV name prefix (default NatWest)")
    ap.add_argument("--tax-year", action="append", type=_tax_year_arg,
                    metavar="YYYY-YYYY|all",
                    help="with --output-dir: write only these tax years, or 'all' "
                         "(default: every year that has data)")
    ap.add_argument("--check", action="store_true",
                    help="validate and report coverage; write nothing")
    ap.add_argument("--force", action="store_true",
                    help="allow a CSV to be replaced by one with fewer rows")
    ap.add_argument("--mask", action="store_true",
                    help="mask file names and any quoted statement text "
                         "(letters -> X, digits -> 9) so output is safe to paste; "
                         "default is cleartext")
    ap.add_argument("--oldest-first", action="store_true",
                    help="write rows oldest first (default is newest first)")
    args = ap.parse_args(argv)

    if args.output and args.output_dir:
        ap.error("use either --output or --output-dir, not both")
    if args.tax_year and not args.output_dir:
        ap.error("--tax-year needs --output-dir")
    if not (args.output or args.output_dir or args.check):
        ap.error("give --output FILE (or -), --output-dir DIR, or --check")

    show = mask if args.mask else (lambda text: text)
    msg = sys.stderr if args.output == "-" else sys.stdout   # keep stdout for the CSV

    def say(text=""):
        print(text, file=msg)

    def describe(exc):
        # With --mask only the exception type is shown (messages can quote data).
        return type(exc).__name__ if args.mask else f"{type(exc).__name__}: {exc}"

    pdfs = collect_pdfs(args.inputs, show)
    if not pdfs:
        print("ERROR: no PDF files found", file=sys.stderr)
        return 2

    statements, errors = [], []
    for number, path in enumerate(pdfs, start=1):
        label = f"[{number}] {show(path.name)}"
        try:
            pages = read_pages(path)
        except Exception as exc:
            errors.append(f"{label}: could not read PDF ({describe(exc)})")
            if not args.mask:
                traceback.print_exc()
            continue
        try:
            st = parse_statement(pages, mask_quotes=args.mask)
        except StatementError as exc:
            errors.extend(f"{label}: {e}" for e in exc.errors)
            continue
        except Exception as exc:          # a bug, not a bad statement
            errors.append(f"{label}: internal error while parsing ({describe(exc)})")
            if not args.mask:
                traceback.print_exc()
            continue
        statements.append(st)
        say(f"{label}: {st.period_start:%d %b %Y} to {st.period_end:%d %b %Y}, "
            f"{len(st.rows)} transactions, OK")

    ledger = None
    if statements and not errors:
        try:
            ledger = combine(statements)
        except StatementError as exc:
            errors.extend(exc.errors)

    if errors:
        say(f"\nErrors ({len(errors)}):")
        for e in errors:
            say(f"  ERROR: {e}")
        say("\nNothing was written because errors were found.")
        return 1

    warnings = list(ledger.warnings)
    covered_from = min(s.period_start for s in ledger.statements)
    covered_to = max(s.period_end for s in ledger.statements)
    say(f"\nCoverage: {covered_from:%d %b %Y} to {covered_to:%d %b %Y}, "
        f"{len(ledger.statements)} statements, {len(ledger.rows)} transactions")

    # --- decide what would be written: [(path or None for stdout, rows)] -----
    plan = []
    if args.output_dir or (args.check and not args.output):
        years = rows_by_tax_year(ledger.rows)
        asked = args.tax_year or ["all"]
        wanted = sorted(years) if "all" in asked else sorted(set(asked))
        for year in wanted:
            if year not in years:
                warnings.append(f"{year}: no transactions; no file written")
                continue
            warnings.extend(year_coverage(ledger, year))
            if args.output_dir:
                plan.append((args.output_dir / f"{args.prefix}_{year}.csv",
                             years[year]))
    elif args.output:
        if ledger.rows:
            plan.append((None if args.output == "-" else Path(args.output),
                         ledger.rows))
        else:
            warnings.append("no transactions in any statement; no file written")

    for w in warnings:
        say(f"WARNING: {w}")

    if args.check:
        say("\n--check: nothing written.")
        return 3 if warnings else 0

    # --- check every target before writing any of them ------------------------
    problems, existing = [], {}
    for path, rows in plan:
        if path is None:
            continue
        if not args.output_dir and not path.parent.is_dir():
            problems.append(f"directory {path.parent.name!r} does not exist")
            continue
        try:
            check_writable(path)
        except PermissionError as exc:
            problems.append(str(exc))
            continue
        existing[path] = count_rows(path)
        if existing[path] is not None and len(rows) < existing[path] and not args.force:
            problems.append(f"{path.name} already has {existing[path]} rows and this "
                            f"run would write {len(rows)}; give every statement, or "
                            f"use --force")
    if problems:
        say(f"\nErrors ({len(problems)}):")
        for p in problems:
            say(f"  ERROR: {p}")
        say("\nNothing was written.")
        return 1

    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    say()
    for path, rows in plan:
        text = render_csv(ledger.sort_code, ledger.account_number, rows,
                          newest_first=not args.oldest_first)
        span = f"{rows[0].date:%d %b %Y} to {rows[-1].date:%d %b %Y}"
        if path is None:
            sys.stdout.write(text)
            say(f"stdout: {len(rows)} rows, {span}")
        else:
            safe_write(path, text)
            old = existing.get(path)
            note = f" (replaced a file of {old} rows)" if old is not None else ""
            say(f"{path.name}: {len(rows)} rows, {span}{note}")
    return 3 if warnings else 0


if __name__ == "__main__":
    sys.exit(main())
