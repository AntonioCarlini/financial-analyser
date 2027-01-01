import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import standard_csv
from statement_ingester.providers import amex

HEADER = "Date,Description,Card Member,Account #,Amount\n"
# Made-up data, deliberately not in date order.
EXPORT = HEADER + """\
09/04/2026,EXAMPLE SHOP,A PERSON,-00000,12.50
07/04/2026,PAYMENT RECEIVED,A PERSON,-00000,-100.00
08/04/2026,"EXAMPLE, CAFE",B PERSON,-00001,4.00
"""


class AmexConverterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name, "amex.csv")
        self.output = Path(tmp.name, "out.csv")

    def convert(self, text):
        self.source.write_text(text, encoding="utf-8")
        standard_csv.write(self.output, amex.parse(self.source), amex.SUPPORTED)
        return standard_csv.read(self.output)

    def test_signs_order_and_source_lines(self):
        rows = self.convert(EXPORT)
        self.assertEqual([r["source_line"] for r in rows], [3, 4, 2])
        self.assertEqual([r["amount"] for r in rows],
                         [Decimal("100.00"), Decimal("-4.00"), Decimal("-12.50")])
        self.assertEqual([r["card_holder"] for r in rows],
                         ["A PERSON", "B PERSON", "A PERSON"])
        self.assertIsNone(rows[0]["balance"])
        self.assertIn("balance", rows[0].unsupported)

    def test_pasted_header_fails(self):
        with self.assertRaisesRegex(ValueError, "line 5.*repeated header"):
            self.convert(EXPORT + HEADER)

    def test_missing_column_fails(self):
        with self.assertRaisesRegex(ValueError, "Account #"):
            self.convert("Date,Description,Card Member,Amount\n")


if __name__ == "__main__":
    unittest.main()
