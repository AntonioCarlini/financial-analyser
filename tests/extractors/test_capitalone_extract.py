import unittest
from datetime import date
from pathlib import Path

from extractors import extract_capitalone as cap

FIXTURE = Path(__file__).parent / "fixtures" / "capitalone" / "clean.txt"


def pages(text=None):
    return (text or FIXTURE.read_text(encoding="utf-8")).split("\f")


def amounts(rows):
    return [(r["credit"], r["debit"]) for r in rows]


class CurrentBehaviour(unittest.TestCase):
    """Records what the verified script does today."""

    def test_clean_statement(self):
        sd, rows = cap.parse_pages(pages())
        self.assertEqual(sd, date(2025, 4, 21))
        self.assertEqual([r["posting_date"] for r in rows],
                         ["2025-03-28", "2025-04-02", "2025-04-04", "2025-04-10"])
        self.assertEqual(amounts(rows),
                         [("100.00", ""), ("", "12.50"), ("", "3.20"), ("", "25.00")])
        self.assertEqual(rows[1]["description"], "SHOP LONDON")
        self.assertEqual(rows[1]["transaction_date"], "2025-04-01")
        self.assertEqual(rows[0]["transaction_date"], "")

    def test_unnumbered_boilerplate_page_is_harmless(self):
        # the page that breaks the strict rewrite
        self.assertEqual(len(cap.parse_pages(pages())[1]), 4)

    def test_totals_line_is_not_a_row(self):
        self.assertFalse(any("TOTALS" in r["description"]
                             for r in cap.parse_pages(pages())[1]))

    def test_december_rows_on_a_january_statement(self):
        text = "Statement date 21 Jan 25\n28 Dec SHOP on 27 Dec 9.99\n"
        sd, rows = cap.parse_pages([text])
        self.assertEqual(rows[0]["posting_date"], "2024-12-28")
        self.assertEqual(rows[0]["transaction_date"], "2024-12-27")

    def test_alternative_statement_date_patterns(self):
        for head in ("Available to spend as at 21/04/25", "as at 21/04/25"):
            sd, _ = cap.parse_pages([head + "\n02 Apr SHOP 1.00\n"])
            self.assertEqual(sd, date(2025, 4, 21))

    def test_no_statement_date_is_an_error(self):
        with self.assertRaises(ValueError):
            cap.parse_pages(["02 Apr SHOP 1.00\n"])

    def test_transaction_shaped_non_month_aborts_whole_statement(self):
        # current behaviour: KeyError, so the PDF is dropped with a warning
        text = FIXTURE.read_text(encoding="utf-8") + "\n12 Pay as you go 5.00\n"
        with self.assertRaises(KeyError):
            cap.parse_pages(pages(text))


class Holes(unittest.TestCase):
    """Wanted behaviour the script lacks. Each fails today; remove the
    expectedFailure decorator when the fix lands."""

    @unittest.expectedFailure
    def test_unmatched_transaction_like_line_is_an_error(self):
        text = FIXTURE.read_text(encoding="utf-8") + "\n12 Apr SHOP WITH NO AMOUNT\n"
        with self.assertRaises(ValueError):
            cap.parse_pages(pages(text))

    @unittest.expectedFailure
    def test_refund_is_a_credit(self):
        # ASSUMPTION: refund wording/layout is a guess until we see a real one
        text = "Statement date 21 Apr 25\n10 Apr REFUND SHOP on 09 Apr 12.50\n"
        _, rows = cap.parse_pages([text])
        self.assertEqual(amounts(rows), [("12.50", "")])


if __name__ == "__main__":
    unittest.main()
