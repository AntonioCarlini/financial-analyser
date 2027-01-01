"""Convert an American Express CSV download to the standard transaction CSV.

    python -m statement_ingester.providers.amex amex.csv -o standard.csv

The file may be several downloads pasted together, in any date order, with a
single header line.
"""

import argparse
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import standard_csv

SUPPORTED = {"card_holder", "type", "source_file", "source_line"}

COLUMNS = ("Date", "Description", "Card Member", "Account #", "Amount")


def _row(raw, account_type, source_file, source_line):
    if None in raw or None in raw.values():
        raise ValueError("wrong number of fields")
    if tuple(raw[name] for name in COLUMNS) == COLUMNS:
        raise ValueError("repeated header line")
    # Amex shows spending as positive; the standard format shows it as negative.
    amount = -Decimal(raw["Amount"].strip().replace(",", ""))
    return {
        "date": datetime.strptime(raw["Date"].strip(), "%d/%m/%Y").date(),
        "source": "amex-csv",
        "account_type": account_type,
        "account_ref": raw["Account #"].strip(),
        # A credit may be a refund or a repayment: the file does not say which.
        "kind": "payment" if amount < 0 else "other",
        "type": "AMEX",
        "description": raw["Description"].strip(),
        "amount": amount,
        "currency": "GBP",
        "card_holder": raw["Card Member"].strip(),
        "source_file": source_file,
        "source_line": source_line,
    }


def parse(path, account_type="card"):
    """Return row dicts, oldest first; `source_line` keeps the file's order."""
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = set(COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        # Records are counted from 2, as the header is line 1.
        for source_line, raw in enumerate(reader, start=2):
            try:
                rows.append(_row(raw, account_type, Path(path).name, source_line))
            except (ValueError, InvalidOperation) as exc:
                raise ValueError(f"{path} line {source_line}: {exc!r}") from None
    return sorted(rows, key=lambda row: row["date"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("input", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.output.resolve() == args.input.resolve():
        ap.error("output must differ from input")
    try:
        rows = parse(args.input)
        standard_csv.write(args.output, rows, SUPPORTED)
    except (OSError, ValueError) as exc:
        ap.exit(1, f"error: {exc}\n")
    print(f"{len(rows)} rows written to {args.output}")


if __name__ == "__main__":
    main()
