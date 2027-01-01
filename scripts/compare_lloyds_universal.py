#!/usr/bin/env python3
"""Temporary: check bank-lloyds-universal against bank-lloyds for a data file.

    python3 scripts/compare_lloyds_universal.py DATA_FILE [flow-analyser options]

Converts every bank-lloyds statement into a temporary directory, compares the
loaded transactions, then compares flow-analyser's output from both routes.
"""

import difflib
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import standard_csv
from flow_analyser.core.types import AnalysisResults
from flow_analyser.loaders import load_statement_by_type
from statement_ingester.providers import lloyds


def run_flow(data_file, options):
    command = [sys.executable, str(ROOT / "flow-analyser.py"), "--data-file", str(data_file)]
    result = subprocess.run(command + options, capture_output=True, text=True)
    return f"{result.stdout}{result.stderr}exit status {result.returncode}\n"


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    data_file = Path(sys.argv[1]).resolve()
    base = data_file.parent
    data = yaml.safe_load(data_file.read_text(encoding="utf-8"))

    # The temporary data file lives elsewhere, so make every path absolute.
    for key in ("control_file", "extra_info_file"):
        if data.get(key):
            data[key] = str(base / data[key])

    checked, problems, converted = 0, 0, {}
    with tempfile.TemporaryDirectory() as tmp:
        originals = yaml.safe_load(data_file.read_text(encoding="utf-8"))
        for year in originals["tax_years"]:
            for statement in year.get("statements", []):
                statement["file"] = str(base / statement["file"])

        data["tax_years"] = originals["tax_years"]
        original_copy = Path(tmp, "original.yaml")
        original_copy.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

        for year in data["tax_years"]:
            statements = []
            for statement in year.get("statements", []):
                if statement["type"] == "bank-lloyds":
                    source = statement["file"]
                    target = str(Path(tmp, f"{checked + problems}.csv"))
                    try:
                        standard_csv.write(target, lloyds.parse(source), lloyds.SUPPORTED)
                        stats = AnalysisResults()
                        old = load_statement_by_type("bank-lloyds", source, False, stats, None)
                        new = load_statement_by_type(
                            "bank-lloyds-universal", target, False, stats, None)
                    except Exception as exc:
                        print(f"FAILED    {source}: {exc}")
                        problems += 1
                    else:
                        # sort_code differs by design: the converter drops a leading '
                        key = lambda t: (t.line_number, t.date, t.transaction_type,
                                         t.description, t.debit, t.credit, t.balance,
                                         t.account_number)
                        same = list(map(key, old)) == list(map(key, new))
                        print(f"{'same' if same else 'DIFFERENT':<9} {len(old):>5} rows  {source}")
                        checked += 1
                        problems += not same
                        converted[target] = source
                        statement = {**statement, "type": "bank-lloyds-universal",
                                     "file": target}
                statements.append(statement)
            year["statements"] = statements

        universal_copy = Path(tmp, "universal.yaml")
        universal_copy.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

        # List every transaction under its category, as well as the totals.
        control = yaml.safe_load(Path(data["control_file"]).read_text(encoding="utf-8"))
        options = ["--analyse", "--print-report", "yes"]
        for category in control["categories"]:
            options += ["--display-category", str(category)]
        options += sys.argv[2:]

        before = run_flow(original_copy, options)
        after = run_flow(universal_copy, options)
        for target, source in converted.items():
            after = after.replace(target, source)

    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                     "bank-lloyds", "bank-lloyds-universal", lineterm=""))
    print("\n".join(diff[:60]))
    print(f"\n{checked} statements compared, {problems} problems")
    print(f"flow-analyser output: {'DIFFERENT' if diff else 'identical'} "
          f"({len(before.splitlines())} lines)")
    return 1 if problems or diff or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
