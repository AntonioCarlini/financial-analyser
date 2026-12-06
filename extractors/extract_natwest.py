#!/usr/bin/env python3
"""Turn NatWest statement PDFs into one CSV per UK tax year.

Standalone: depends only on the standard library and pdfplumber, not on the rest
of the repo (like extract_capitalone.py).

Usage:
    python extract_natwest.py STATEMENT.pdf|DIR [...] --output-dir OUT [--prefix NatWest]
                              [--tax-year 2025-2026 ...] [--mask] [--oldest-first]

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
(tests/analyser/test_natwest_extract.py imports this file):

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
"""

import argparse
import csv
import re
import sys
import traceback
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

# Leading phrase of a transaction description, as printed by NatWest.  Only
# phrases seen in real statements belong here; an unknown phrase is an error so
# that new vocabulary is noticed.
KNOWN_TYPES = ("OnLine Transaction", "Automated Credit", "Interest")

GAP_WARNING_DAYS = 7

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


def mask(text):
    """Letters -> X, digits -> 9.  Safe to print."""
    return re.sub(r"\d", "9", re.sub(r"[A-Za-z]", "X", text))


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

    # --- reconciliation against the summary ----------------------------------
    if bf_date != period_start:
        err("BROUGHT FORWARD date is not the start of the period")
    if opening != summary["previous"]:
        err("BROUGHT FORWARD balance differs from Previous Balance")
    if prev_balance != summary["new"]:
        err("final balance differs from New Balance")
    if not any("row " in e for e in errors):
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
    """Check a set of statements belongs together; return a Ledger."""
    errors, warnings = [], []
    if not statements:
        raise StatementError(["no statements"])

    if len({(s.sort_code, s.account_number) for s in statements}) != 1:
        raise StatementError(["statements are for more than one account; "
                              "process each account separately"])

    ordered = sorted(statements, key=lambda s: (s.period_start, s.period_end))
    for a, b in zip(ordered, ordered[1:]):
        label = (f"{a.period_start:%d %b %Y}-{a.period_end:%d %b %Y} and "
                 f"{b.period_start:%d %b %Y}-{b.period_end:%d %b %Y}")
        if a.period_start == b.period_start:
            errors.append(f"two statements start on the same day ({label})")
        elif a.closing_balance != b.opening_balance:
            errors.append(f"balance chain broken between statements {label}")
        elif (b.period_start - a.period_end).days > GAP_WARNING_DAYS:
            warnings.append(f"gap of more than {GAP_WARNING_DAYS} days between "
                            f"statements {label}")
    if errors:
        raise StatementError(errors)

    rows = [r for s in ordered for r in s.rows]
    return Ledger(ordered[0].sort_code, ordered[0].account_number,
                  ordered, rows, warnings)


def tax_year_label(d):
    start = d.year if (d.month, d.day) >= (4, 6) else d.year - 1
    return f"{start}-{start + 1}"


def rows_by_tax_year(rows):
    """Chronological rows -> {'2025-2026': [Row, ...]} (order kept)."""
    years = {}
    for row in rows:
        years.setdefault(tax_year_label(row.date), []).append(row)
    return years


def write_csv(path, sort_code, account_number, rows, newest_first=True):
    """Write rows (given oldest first) in the Lloyds column layout."""
    ordered = list(reversed(rows)) if newest_first else list(rows)
    with open(path, "w", newline="", encoding="utf-8") as handle:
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
    ap.add_argument("--output-dir", "-o", required=True, type=Path)
    ap.add_argument("--prefix", default="NatWest", help="CSV name prefix (default NatWest)")
    ap.add_argument("--tax-year", action="append", metavar="YYYY-YYYY",
                    help="only write these tax years (all PDFs are still read)")
    ap.add_argument("--mask", action="store_true",
                    help="mask file names and any quoted statement text "
                         "(letters -> X, digits -> 9) so output is safe to paste; "
                         "default is cleartext")
    ap.add_argument("--oldest-first", action="store_true",
                    help="write rows oldest first (default is newest first)")
    args = ap.parse_args(argv)

    show = mask if args.mask else (lambda text: text)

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
        print(f"{label}: {st.period_start:%d %b %Y} to {st.period_end:%d %b %Y}, "
              f"{len(st.rows)} transactions, OK")

    ledger = None
    if statements and not errors:
        try:
            ledger = combine(statements)
        except StatementError as exc:
            errors.extend(exc.errors)

    if errors:
        print(f"\nErrors ({len(errors)}):")
        for e in errors:
            print(f"  ERROR: {e}")
        print("\nNo CSV was written because errors were found.")
        return 1

    for w in ledger.warnings:
        print(f"WARNING: {w}")

    years = rows_by_tax_year(ledger.rows)
    wanted = set(args.tax_year) if args.tax_year else set(years)
    unknown = wanted - set(years)
    if unknown:
        print(f"ERROR: no transactions found for tax year(s): {', '.join(sorted(unknown))}",
              file=sys.stderr)
        return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    print()
    for year in sorted(wanted):
        rows = years[year]
        out = args.output_dir / f"{args.prefix}_{year}.csv"
        write_csv(out, ledger.sort_code, ledger.account_number, rows,
                     newest_first=not args.oldest_first)
        print(f"{year}: {len(rows)} transactions, "
              f"{rows[0].date:%d %b %Y} to {rows[-1].date:%d %b %Y} -> {out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
