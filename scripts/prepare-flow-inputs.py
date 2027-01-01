#!/usr/bin/env python3
"""Build everything flow-analyser needs from a data file.

    python3 scripts/prepare-flow-inputs.py DATA_FILE OUTPUT_DIR

Each bank-lloyds and credit-card-amex statement is converted to the standard CSV in OUTPUT_DIR, and
OUTPUT_DIR/data.yaml is written: a copy of DATA_FILE that uses the converted
files. DATA_FILE and the raw statements are never changed.

A Lloyds statement may set `account_type: savings` (the default is current).
"""

import argparse
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import standard_csv
from statement_ingester.providers import amex, lloyds

CONVERTERS = {"bank-lloyds": lloyds, "credit-card-amex": amex}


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
    for year in data.get("tax_years", []):
        for statement in year.get("statements", []):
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

    if not failures:
        target_data.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return len(converted), failures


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
    print(f"{count} statements converted into {args.output_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
