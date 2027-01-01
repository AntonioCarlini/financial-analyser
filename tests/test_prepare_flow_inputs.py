import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from flow_analyser.core.data import load_data_file
from flow_analyser.core.types import AnalysisResults
from flow_analyser.loaders import load_statement_by_type

SCRIPT = Path(__file__).parent.parent / "scripts" / "prepare-flow-inputs.py"

# Made-up data, newest first.
EXPORT = """\
Transaction Date,Transaction Type,Sort Code,Account Number,Transaction Description,Debit Amount,Credit Amount,Balance
09/04/2026,FPI,'00-00-00,00000000,EXAMPLE LTD,,100.00,1055.00
07/04/2026,DD,'00-00-00,00000000,EXAMPLE ENERGY,45.00,,955.00
"""

DATA = """\
control_file: control.yaml
tax_years:
  - year: "2026-2027"
    statements:
      - {type: bank-lloyds, file: ../data/lloyds.csv}
      - {type: credit-card-capital-one, file: ../data/card.csv}
"""


class PrepareFlowInputsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("data", "rules"):
            (self.root / name).mkdir()
        (self.root / "data" / "lloyds.csv").write_text(EXPORT, encoding="utf-8")
        (self.root / "rules" / "data.yaml").write_text(DATA, encoding="utf-8")

    def run_script(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "rules/data.yaml", "gen/"],
            cwd=self.root, capture_output=True, text=True)

    def test_output_loads_in_flow(self):
        self.assertEqual(self.run_script().returncode, 0)
        control, years, _ = load_data_file(self.root / "gen" / "data.yaml")
        self.assertEqual(Path(control).resolve(), (self.root / "rules/control.yaml").resolve())
        lloyds, card = years[0]["statements"]
        self.assertEqual(Path(card["file"]).resolve(), (self.root / "data/card.csv").resolve())
        rows = load_statement_by_type(
            "bank-lloyds", lloyds["file"], False, AnalysisResults(), None)
        self.assertEqual(
            [(t.line_number, t.debit, t.credit, t.balance) for t in rows],
            [(2, Decimal("0"), Decimal("100.00"), Decimal("1055.00")),
             (3, Decimal("45.00"), Decimal("0"), Decimal("955.00"))])

    def test_failure_leaves_no_data_file(self):
        self.run_script()
        (self.root / "data" / "lloyds.csv").write_text("wrong\n1\n", encoding="utf-8")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAILED", result.stderr)
        self.assertFalse((self.root / "gen" / "data.yaml").exists())


if __name__ == "__main__":
    unittest.main()
