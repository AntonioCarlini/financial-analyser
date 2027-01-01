"""Convert a Lloyds bank CSV export to the standard transaction CSV.

    python -m statement_ingester.providers.lloyds export.csv -o standard.csv
"""

import argparse
import csv
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import standard_csv

SUPPORTED = {"sort_code", "type", "balance", "source_file", "source_line"}

KINDS = {
    "BGC": "deposit", "CSH": "deposit", "DEP": "deposit", "FPI": "deposit",
    "CHQ": "payment", "DD": "payment", "DEB": "payment", "FPO": "payment",
    "SO": "payment", "CPT": "withdrawal", "TFR": "transfer",
}

# The direction each transaction type should go: +1 money in, -1 money out,
# 0 either way.
DIRECTIONS = {
    "BGC": 1,   # bank giro credit
    "CHQ": -1,  # cheque paid to someone else
    "COR": 0,   # correction by the bank
    "CPT": -1,  # cashpoint withdrawal
    "CSH": 1,   # cash paid in
    "DD": -1,   # direct debit
    "DEB": 0,   # debit card payment or refund
    "DEP": 1,   # deposit of a cheque
    "FPI": 1,   # faster payment in
    "FPO": -1,  # faster payment out
    "SO": -1,   # standing order
    "TFR": 0,   # transfer
}


def check(rows):
    """Return warnings about transaction types. None of them stops a conversion."""
    warnings = []
    for row in sorted(rows, key=lambda r: r["source_line"]):
        code, amount, line = row["type"], row["amount"], row["source_line"]
        if code not in DIRECTIONS:
            warnings.append(f"line {line}: unknown transaction type '{code}'")
        elif DIRECTIONS[code] * amount < 0:
            expected = "in" if DIRECTIONS[code] > 0 else "out"
            warnings.append(f"line {line}: {code} expected money {expected}, "
                            f"but the amount is {amount:,.2f}")
    return warnings


def _money(text):
    text = text.strip().replace(",", "")
    return Decimal(text) if text else Decimal("0")


def _row(raw, account_type, source_file, source_line):
    get = lambda name: raw[name].strip()
    debit, credit = _money(raw["Debit Amount"]), _money(raw["Credit Amount"])
    if debit and credit:
        raise ValueError("both a debit and a credit")
    return {
        "date": datetime.strptime(get("Transaction Date"), "%d/%m/%Y").date(),
        "source": "lloyds-csv",
        "account_type": account_type,
        "account_ref": get("Account Number"),
        "sort_code": get("Sort Code").lstrip("'"),
        "kind": KINDS.get(get("Transaction Type"), "other"),
        "type": get("Transaction Type"),
        "description": get("Transaction Description"),
        "amount": credit - debit,
        "currency": "GBP",
        "balance": Decimal(get("Balance").replace(",", "")),
        "source_file": source_file,
        "source_line": source_line,
    }


def _chains(rows):
    return all(b["balance"] == a["balance"] + b["amount"] for a, b in zip(rows, rows[1:]))


def parse(path, account_type="current"):
    """Return row dicts, oldest first. The running balance decides the order."""
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        # Records are counted from 2, as the header is line 1.
        for source_line, raw in enumerate(reader, start=2):
            try:
                rows.append(_row(raw, account_type, Path(path).name, source_line))
            except (KeyError, ValueError, InvalidOperation, AttributeError) as exc:
                raise ValueError(f"{path} line {reader.line_num}: {exc!r}") from None
    if len({(r["sort_code"], r["account_ref"]) for r in rows}) > 1:
        raise ValueError(f"{path}: more than one account in the file")
    for ordered in (rows[::-1], rows):  # newest-first exports are tried first
        if _chains(ordered):
            return ordered
    raise ValueError(f"{path}: balances do not add up in either row order")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("input", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--account-type", choices=["current", "savings"], default="current")
    args = ap.parse_args(argv)
    if args.output.resolve() == args.input.resolve():
        ap.error("output must differ from input")
    try:
        rows = parse(args.input, args.account_type)
        standard_csv.write(args.output, rows, SUPPORTED)
        for warning in check(rows):
            print(f"WARNING {args.input}: {warning}", file=sys.stderr)
    except (OSError, ValueError) as exc:
        ap.exit(1, f"error: {exc}\n")
    print(f"{len(rows)} rows written to {args.output}")


if __name__ == "__main__":
    main()
