import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from flow_analyser.core.data import load_data_file
from flow_analyser.core.types import AnalysisResults
from flow_analyser.loaders import load_statement_by_type
from statement_ingester.providers import capitalone, natwest
from tests.test_capitalone_provider import load
from tests.test_natwest_provider import build as natwest_pages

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
      - {type: debit-monzo, file: ../data/card.csv}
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


PDF_DATA = """\
pdf_sources:
  credit-card-capital-one: ../data/capone/202?-??-??.pdf
control_file: control.yaml
tax_years:
  - year: "2025-2026"
    statements:
      - type: credit-card-capital-one
"""


class CapitalOnePdfTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # A space in the path, as real directories may have one.
        self.root = Path(tmp.name, "my files")
        (self.root / "data" / "capone").mkdir(parents=True)
        (self.root / "rules").mkdir()
        (self.root / "rules" / "data.yaml").write_text(PDF_DATA, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("prepare", SCRIPT)
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)

    def build(self):
        err = io.StringIO()
        with mock.patch.object(capitalone, "extract_transactions",
                               lambda path: capitalone.parse_pages(load())), \
                redirect_stderr(err):
            return self.script.build(self.root / "rules/data.yaml", self.root / "gen")

    def add_pdf(self, name):
        (self.root / "data" / "capone" / name).write_bytes(b"")

    def test_pdfs_become_the_year_file(self):
        self.add_pdf("2025-04-21.pdf")
        self.add_pdf("letter.pdf")  # does not match the pattern
        self.assertEqual(self.build(), (1, []))
        _, years, _ = load_data_file(self.root / "gen" / "data.yaml")
        rows = load_statement_by_type(
            "credit-card-capital-one", years[0]["statements"][0]["file"],
            False, AnalysisResults(), None)
        self.assertEqual([(t.line_number, t.debit, t.credit) for t in rows],
                         [(3, Decimal("0"), Decimal("5.00")),  # newest first
                          (2, Decimal("25.00"), Decimal("0"))])
        self.assertEqual({t.transaction_type for t in rows}, {"CAPITAL_ONE"})
        self.assertNotIn("pdf_sources", (self.root / "gen/data.yaml").read_text())

    def test_no_matching_pdfs_fails(self):
        _, failures = self.build()
        self.assertIn("no PDF files match", failures[0])
        self.assertFalse((self.root / "gen" / "data.yaml").exists())


NATWEST_DATA = """\
pdf_sources:
  bank-natwest: ../data/natwest/*.pdf
control_file: control.yaml
tax_years:
  - year: "2025-2026"
    statements:
      - type: bank-natwest
"""


class NatWestPdfTests(unittest.TestCase):
    def test_pdfs_become_the_year_file(self):
        pages = natwest_pages((date(2026, 3, 28), date(2026, 4, 27)), "100.00",
                              [(30, "MAR", "50.00"), (5, "APR", "-20.00"),
                               (10, "APR", "5.00")])
        spec = importlib.util.spec_from_file_location("prepare", SCRIPT)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data" / "natwest").mkdir(parents=True)
            (root / "data" / "natwest" / "statement.pdf").write_bytes(b"")
            (root / "rules").mkdir()
            (root / "rules" / "data.yaml").write_text(NATWEST_DATA, encoding="utf-8")
            with mock.patch.object(natwest, "read_pages", lambda path: pages), \
                    redirect_stderr(io.StringIO()):
                result = script.build(root / "rules/data.yaml", root / "gen")
            self.assertEqual(result, (1, []))
            _, years, _ = load_data_file(root / "gen" / "data.yaml")
            rows = load_statement_by_type(
                "bank-natwest", years[0]["statements"][0]["file"],
                False, AnalysisResults(), None)
        self.assertEqual(
            [(t.line_number, t.debit, t.credit, t.balance) for t in rows],
            [(2, Decimal("20.00"), Decimal("0"), Decimal("130.00")),  # newest first
             (3, Decimal("0"), Decimal("50.00"), Decimal("150.00"))])


if __name__ == "__main__":
    unittest.main()
