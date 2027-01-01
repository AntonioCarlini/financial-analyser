import unittest
from decimal import Decimal

from statement_ingester.providers import lloyds


def row(code, amount, source_line=2):
    return {"type": code, "amount": Decimal(amount), "source_line": source_line}


class LloydsCheckTests(unittest.TestCase):
    def test_expected_directions_are_silent(self):
        rows = [row("DD", "-1"), row("FPI", "1"), row("TFR", "-1"), row("TFR", "1")]
        self.assertEqual(lloyds.check(rows), [])

    def test_wrong_direction(self):
        warnings = lloyds.check([row("DD", "5", 3), row("BGC", "-5", 2)])
        self.assertEqual(len(warnings), 2)
        self.assertIn("line 2: BGC expected money in", warnings[0])
        self.assertIn("line 3: DD expected money out", warnings[1])

    def test_unknown_type(self):
        self.assertIn("unknown transaction type 'ZZZ'", lloyds.check([row("ZZZ", "1")])[0])


if __name__ == "__main__":
    unittest.main()
