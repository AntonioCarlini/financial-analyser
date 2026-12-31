"""Scottish Widows contract notes through the real data-file CLI, adapter and store.

Text stands in for PDFs: extract_text is patched to read the dummy .pdf file as text, so the
real adapter, Run, prepare() and Store are all exercised (test_cli_datafile.py uses a toy
adapter and a fake store). Covers: scheme_name matching and mismatch, the EMPTY status, events
coverage printing no gap report, and idempotence.
"""
import contextlib
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from statement_ingester.__main__ import main
from statement_ingester.providers.scottishwidows import ScottishWidowsContractNoteParser

FIXTURES = Path(__file__).parent / "fixtures" / "scottishwidows"
SCHEME = "Example Group Pension Scheme"          # as printed in the fixtures
REF = "TS1234567"                                # the fixtures' Membership number

DATA = """\
store: out/store
people:
  AB:
    accounts:
      - name: Scottish Widows pension
        account_type: PENSION
        account_ref: "{ref}"
{scheme}        sources:
          - type: scottishwidows-contract-note
            files: scottishwidows/????-??-??-Contract-Note*.pdf
"""

NOTES = {                                         # file name -> fixture text it holds
    "2022-10-21-Contract-Note.pdf": "both_sections",
    "2024-11-22-Contract-Note.pdf": "empty_note",
}


def read_as_text(path):
    return Path(path).read_text(encoding="utf-8")


class ScottishWidowsCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "finance"
        (self.root / "scottishwidows").mkdir(parents=True)
        for name, fixture in NOTES.items():
            text = (FIXTURES / f"{fixture}.txt").read_text(encoding="utf-8")
            (self.root / "scottishwidows" / name).write_text(text, encoding="utf-8")
        patcher = mock.patch.object(ScottishWidowsContractNoteParser, "extract_text",
                                    staticmethod(read_as_text))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = self.root / "out" / "store"

    def run_cli(self, scheme_name=None, ref=REF, *extra):
        scheme = f"        scheme_name: {scheme_name}\n" if scheme_name is not None else ""
        path = self.root / "ingest.yaml"
        path.write_text(DATA.format(ref=ref, scheme=scheme), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--data-file", str(path), *extra])
        return code, out.getvalue() + err.getvalue()

    def transaction_rows(self):
        path = self.store / "AB_transactions.csv"
        if not path.exists():
            return []
        with open(path, newline="", encoding="utf-8") as fh:
            return list(csv.reader(fh))[1:]

    def store_bytes(self):
        return {p.name: p.read_bytes() for p in sorted(self.store.glob("*.csv"))}

    # ---- the basic run, EMPTY and events coverage ---------------------------------

    def test_buy_and_sell_are_stored_and_an_empty_note_is_reported_not_stored(self):
        code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertIn("ADDED     2022-10-21-Contract-Note.pdf  [PENSION]  transactions 2", out)
        self.assertRegex(out, r"EMPTY +2024-11-22-Contract-Note\.pdf +\[PENSION\] +no transactions")
        self.assertIn("added 1, empty 1", out)
        self.assertEqual(len(self.transaction_rows()), 2)         # the empty note added nothing

    def test_events_coverage_prints_no_gap_report(self):
        code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertNotIn("Missing statements", out)
        self.assertNotIn("Dates not covered", out)

    def test_a_second_run_changes_nothing(self):
        self.assertEqual(self.run_cli()[0], 0)
        before = self.store_bytes()
        code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertIn("UNCHANGED 2022-10-21-Contract-Note.pdf", out)
        self.assertNotIn("ADDED", out)
        self.assertEqual(self.store_bytes(), before)

    # ---- scheme_name --------------------------------------------------------------

    def test_a_matching_scheme_name_is_accepted_ignoring_case_and_spacing(self):
        code, out = self.run_cli(scheme_name='"  example   GROUP pension   scheme "')
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.transaction_rows()), 2)

    def test_a_different_scheme_name_rejects_the_file_without_quoting_either_name(self):
        code, out = self.run_cli(scheme_name='"Some Other Scheme"')
        self.assertEqual(code, 2, out)
        self.assertIn("REJECTED  2022-10-21-Contract-Note.pdf", out)
        self.assertIn("scheme name in the statement differs from scheme_name in the data file", out)
        self.assertNotIn(SCHEME, out)
        self.assertNotIn("Some Other Scheme", out)
        self.assertEqual(self.transaction_rows(), [])

    def test_no_scheme_name_means_no_scheme_check(self):
        code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertNotIn("scheme", out.lower())

    # ---- the other constraints still bite -----------------------------------------

    def test_a_different_membership_number_rejects(self):
        code, out = self.run_cli(ref="ZZ0000000")
        self.assertEqual(code, 2, out)
        self.assertIn("REJECTED", out)
        self.assertEqual(self.transaction_rows(), [])


if __name__ == "__main__":
    unittest.main()
