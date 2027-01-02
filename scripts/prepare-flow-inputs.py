#!/usr/bin/env python3
"""Build everything flow-analyser needs from a data file.

    python3 scripts/prepare-flow-inputs.py DATA_FILE OUTPUT_DIR

Each bank-lloyds and credit-card-amex statement is converted to the standard CSV in OUTPUT_DIR, and
OUTPUT_DIR/data.yaml is written: a copy of DATA_FILE that uses the converted
files. DATA_FILE and the raw statements are never changed.

Capital One and NatWest are converted from PDF statements, so each is named once
for all years:

    pdf_sources:
      credit-card-capital-one: ../data/capone/202?-??-??.pdf
      bank-natwest: ../data/natwest/*.pdf     # one account only

and each tax year that includes one has `- type: ...` with no `file:`.

A Lloyds statement may set `account_type: savings` (the default is current).
"""

import argparse
import glob
import importlib
import io
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import standard_csv
from statement_ingester.providers import amex, lloyds

CONVERTERS = {"bank-lloyds": lloyds, "credit-card-amex": amex}
# type -> (module in statement_ingester.providers, output file name, label)
PDF_CONVERTERS = {
    "credit-card-capital-one": ("capitalone", "CapitalOne-{}.csv", "Capital One"),
    "bank-natwest": ("natwest", "NatWest_{}.csv", "NatWest"),
}


def convert_pdfs(statement_type, pattern, base, out_dir, years):
    """Write one file for each tax year. Return a list of failures."""
    module, filename, label = PDF_CONVERTERS[statement_type]
    # Imported here so that only data files that need it require pdfplumber.
    converter = importlib.import_module(f"statement_ingester.providers.{module}")

    pattern = os.path.expanduser(pattern)
    paths = sorted(glob.glob(os.path.join(glob.escape(str(base)), pattern)))
    if not paths:
        return [f"no PDF files match {pattern} (relative to {base})"]
    targets = {y: out_dir / filename.format(y) for y in years}
    for target in targets.values():
        target.unlink(missing_ok=True)

    args = paths + ["--output-dir", str(out_dir)]
    for year in years:
        args += ["--tax-year", year]
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            status = converter.main(args)
    except SystemExit as exc:  # a bad argument, such as a malformed tax year
        status = exc.code
    # Show problems only, not a line for every PDF that was fine.
    for line in (out.getvalue() + err.getvalue()).splitlines():
        if status not in (0, 3) or "WARNING" in line or "ERROR" in line:
            print(line, file=sys.stderr)
    if status not in (0, 3):  # 3 is written, with coverage warnings
        return [f"{label} conversion failed (see above)"]
    return [f"no {label} transactions for {y}"
            for y, target in targets.items() if not target.exists()]


def build(data_file, out_dir):
    """Return (number of files converted, list of failures)."""
    data_file, out_dir = Path(os.path.abspath(data_file)), Path(os.path.abspath(out_dir))
    base, target_data = data_file.parent, out_dir / "data.yaml"
    if out_dir.resolve() == base.resolve():
        raise ValueError("the output directory cannot be the data file's directory")
    data = yaml.safe_load(data_file.read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    target_data.unlink(missing_ok=True)  # never leave an out-of-date one behind

    def relocate(path):
        """Make a path relative to DATA_FILE work from OUTPUT_DIR."""
        path = os.path.expanduser(path)
        return path if os.path.isabs(path) else os.path.relpath(base / path, out_dir)

    for key in ("control_file", "extra_info_file"):
        if data.get(key):
            data[key] = relocate(data[key])

    converted, failures = {}, []  # converted: output name -> source
    pdf_sources = data.pop("pdf_sources", None) or {}
    unknown = set(pdf_sources) - set(PDF_CONVERTERS)
    if unknown:
        raise ValueError(f"pdf_sources: unsupported types {sorted(unknown)}")
    pdf_years = {}  # type -> tax years that include it
    for year in data.get("tax_years", []):
        for statement in year.get("statements", []):
            kind = statement["type"]
            if kind in PDF_CONVERTERS:
                if "file" in statement:
                    failures.append(f"{year['year']}: remove `file:` from the {kind} "
                                    "entry; it is built from pdf_sources")
                pdf_years.setdefault(kind, []).append(str(year["year"]))
                statement["file"] = PDF_CONVERTERS[kind][1].format(year["year"])
                continue
            converter = CONVERTERS.get(statement["type"])
            if converter is None:
                statement["file"] = relocate(statement["file"])
                continue
            source = (base / os.path.expanduser(statement["file"])).resolve()
            name = source.name
            try:
                if source.parent == out_dir.resolve():
                    raise ValueError("raw statements cannot be in the output directory")
                if converted.get(name, source) != source:
                    raise ValueError(f"another statement is also called {name}")
                if name not in converted:
                    options = {k: statement[k] for k in ("account_type",) if k in statement}
                    rows = converter.parse(source, **options)
                    standard_csv.write(out_dir / name, rows, converter.SUPPORTED)
                    converted[name] = source
                    for warning in getattr(converter, "check", lambda _: [])(rows):
                        print(f"WARNING {source}: {warning}", file=sys.stderr)
            except (OSError, ValueError) as exc:
                failures.append(f"{source}: {exc}")
            statement["file"] = name

    count = len(converted)
    for kind, years in pdf_years.items():
        if kind not in pdf_sources:
            failures.append(f"pdf_sources has no entry for {kind}")
            continue
        problems = convert_pdfs(kind, pdf_sources[kind], base, out_dir, years)
        failures += problems
        count += 0 if problems else len(years)

    if not failures:
        target_data.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return count, failures


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("data_file", type=Path)
    ap.add_argument("output_dir", type=Path)
    args = ap.parse_args(argv)
    try:
        count, failures = build(args.data_file, args.output_dir)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        ap.exit(1, f"error: {exc}\n")
    for failure in failures:
        print(f"FAILED {failure}", file=sys.stderr)
    if failures:
        return 1
    print(f"{count} files written to {args.output_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
