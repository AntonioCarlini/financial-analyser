#!/usr/bin/env python3
"""Temporary: compare the old NatWest extractor with the new provider.

    python3 scripts/compare-natwest.py PDF_OR_DIR... [--tax-year YYYY-YYYY]

Runs both on the same PDFs into temporary directories and compares every
tax-year file, row by row. Nothing is kept.
"""

import csv
import io
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import standard_csv
from extractors import extract_natwest as old
from statement_ingester.providers import natwest as new


def run(module, args, out_dir):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = module.main(args + ["--output-dir", str(out_dir)])
    problems = [l.strip() for l in (out.getvalue() + err.getvalue()).splitlines()
                if "WARNING" in l or "ERROR" in l]
    return code, problems


def old_rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return sorted(
            (line, datetime.strptime(r["Transaction Date"], "%d/%m/%Y").date(),
             r["Transaction Type"],
             r["Transaction Description"] or r["Transaction Type"],
             r["Sort Code"], r["Account Number"],
             Decimal(r["Credit Amount"] or 0) - Decimal(r["Debit Amount"] or 0),
             Decimal(r["Balance"]))
            for line, r in enumerate(csv.DictReader(handle), start=2))


def new_rows(path):
    return sorted((r["source_line"], r["date"], r["type"] or "", r["description"],
                   r["sort_code"], r["account_ref"], r["amount"], r["balance"])
                  for r in standard_csv.read(path))


def main(args):
    if not args:
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory() as tmp:
        old_dir, new_dir = Path(tmp, "old"), Path(tmp, "new")
        old_result, new_result = run(old, args, old_dir), run(new, args, new_dir)
        same = old_result == new_result
        print(f"exit status: old {old_result[0]}, new {new_result[0]}; "
              f"warnings and errors {'match' if same else 'DIFFER'}")
        for line in new_result[1]:
            print(f"  {line}")
        names = sorted({p.name for d in (old_dir, new_dir) for p in d.glob("*.csv")})
        for name in names:
            a, b = old_dir / name, new_dir / name
            if not (a.exists() and b.exists()):
                print(f"DIFFERENT  {name}: only produced by one")
                same = False
                continue
            left, right = old_rows(a), new_rows(b)
            same = same and left == right
            print(f"{'same' if left == right else 'DIFFERENT':<10} {name}: "
                  f"{len(left)} old rows, {len(right)} new")
    print(f"{len(names)} tax years: {'MATCH' if same and names else 'NOT A MATCH'}")
    return 0 if same and names else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
