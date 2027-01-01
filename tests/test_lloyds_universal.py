import dataclasses
import tempfile
import unittest
from pathlib import Path

import standard_csv
from flow_analyser.core.types import AnalysisResults
from flow_analyser.loaders import load_statement_by_type
from statement_ingester.providers import lloyds

# Made-up data, newest first.
EXPORT = """\
Transaction Date,Transaction Type,Sort Code,Account Number,Transaction Description,Debit Amount,Credit Amount,Balance
09/04/2026,FPI,'00-00-00,00000000,EXAMPLE LTD,,100.00,1055.00
07/04/2026,DD,'00-00-00,00000000,EXAMPLE ENERGY,45.00,,955.00
"""


class LloydsUniversalTests(unittest.TestCase):
    def test_matches_the_lloyds_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp, "in.csv"), Path(tmp, "out.csv")
            source.write_text(EXPORT, encoding="utf-8")
            standard_csv.write(target, lloyds.parse(source), lloyds.SUPPORTED)
            stats = AnalysisResults()
            old = load_statement_by_type("bank-lloyds", source, False, stats, None)
            new = load_statement_by_type("bank-lloyds-universal", target, False, stats, None)
        strip = lambda rows: [dataclasses.replace(t, sort_code="") for t in rows]
        self.assertEqual(strip(old), strip(new))


if __name__ == "__main__":
    unittest.main()
