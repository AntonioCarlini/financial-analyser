import csv
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

import standard_csv as sc
from statement_ingester.providers import lloyds

# Made-up data, newest first.
LLOYDS = """\
Transaction Date,Transaction Type,Sort Code,Account Number,Transaction Description,Debit Amount,Credit Amount,Balance
09/04/2026,FPI,'00-00-00,00000000,EXAMPLE LTD,,100.00,1055.00
07/04/2026,DD,'00-00-00,00000000,EXAMPLE ENERGY,45.00,,955.00
"""


class StandardCsvTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name, "in.csv")
        self.output = Path(tmp.name, "out.csv")
        self.source.write_text(LLOYDS, encoding="utf-8")

    def convert(self):
        sc.write(self.output, lloyds.parse(self.source), lloyds.SUPPORTED)
        return sc.read(self.output)

    def test_lloyds_round_trip(self):
        first, second = self.convert()
        self.assertEqual((first["seq"], first["date"]), (1, date(2026, 4, 7)))
        self.assertEqual(first["amount"], Decimal("-45.00"))
        self.assertEqual(second["balance"], Decimal("1055.00"))
        self.assertEqual(first["sort_code"], "00-00-00")
        self.assertIsNone(first["location"])
        self.assertIn("location", first.unsupported)

    def test_new_optional_column_is_filled_with_dash(self):
        fields = sc.FIELDS + (sc.Field("new_column"),)
        with mock.patch.object(sc, "FIELDS", fields), \
                mock.patch.dict(sc.REVISIONS, {sc.REVISION: fields}):
            self.assertIn("new_column", self.convert()[0].unsupported)

    def test_new_required_column_fails(self):
        fields = sc.FIELDS + (sc.Field("new_column", required=True),)
        with mock.patch.object(sc, "FIELDS", fields):
            with self.assertRaisesRegex(sc.StandardCsvError, "new_column"):
                self.convert()
        self.assertFalse(self.output.exists())

    def test_unsupported_or_misspelt_values_fail(self):
        row = lloyds.parse(self.source)[0]
        for key in ("location", "locaton"):
            with self.assertRaises(sc.StandardCsvError):
                sc.write(self.output, [dict(row, **{key: "x"})], lloyds.SUPPORTED)

    def test_unknown_revision_fails(self):
        self.convert()
        self.output.write_text(
            self.output.read_text().replace("txn-1", "txn-9"))
        with self.assertRaisesRegex(sc.StandardCsvError, "revision"):
            sc.read(self.output)

    def test_broken_balance_fails(self):
        self.source.write_text(LLOYDS.replace("1055.00", "9.00"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "balances"):
            lloyds.parse(self.source)

    def test_header_matches_the_spec(self):
        spec = Path(__file__).parent.parent / "docs" / "standard_csv_format.md"
        header = ",".join(f.name for f in sc.FIELDS)
        self.assertIn(header, spec.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
