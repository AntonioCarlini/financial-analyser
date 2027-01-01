import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import standard_csv
from flow_analyser.core.types import AnalysisResults
from flow_analyser.loaders import load_statement_by_type
from statement_ingester.providers import amex

# Made-up data, deliberately not in date order.
EXPORT = """\
Date,Description,Card Member,Account #,Amount
09/04/2026,EXAMPLE SHOP,A PERSON,-00000,12.50
07/04/2026,PAYMENT RECEIVED,B PERSON,-00000,-100.00
"""

CONTROL = SimpleNamespace(statement_handling={
    "credit-card-amex": {"cardholder_mapping": {"A PERSON": "AP"}}})


class StandardLoaderTests(unittest.TestCase):
    def test_amex(self):
        stats = AnalysisResults()
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp, "in.csv"), Path(tmp, "out.csv")
            source.write_text(EXPORT, encoding="utf-8")
            standard_csv.write(target, amex.parse(source), amex.SUPPORTED)
            rows = load_statement_by_type(
                "credit-card-amex", target, False, stats, CONTROL)
        self.assertEqual(
            [(t.line_number, t.debit, t.credit, t.card_holder) for t in rows],
            [(2, Decimal("12.50"), Decimal("0"), "AP"),
             (3, Decimal("0"), Decimal("100.00"), None)])
        self.assertEqual({(t.transaction_type, t.balance) for t in rows},
                         {("AMEX", Decimal("0"))})
        self.assertEqual(stats.warning_count, 1)


if __name__ == "__main__":
    unittest.main()
