import re
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from extractors import extract_capitalone as cap

FIXTURE = Path(__file__).parent / "fixtures" / "capitalone" / "clean.txt"


def clean_text():
    return FIXTURE.read_text(encoding="utf-8")


def load(text=None):
    """Turn fixture text into Pages: 'x1|text' lines, '#headings a b' lines."""
    pages = []
    for chunk in (clean_text() if text is None else text).split("\f"):
        headings, lines = (None, None), []
        for raw in chunk.splitlines():
            if not raw.strip():
                continue
            if raw.startswith("#headings"):
                _, a, b = raw.split()
                headings = (float(a), float(b))
                continue
            m = re.match(r"^(\d+)\|(.*)$", raw)
            lines.append(cap.Line(m[2], float(m[1])) if m else cap.Line(raw, 0.0))
        pages.append(cap.Page(lines, *headings))
    return pages


def mini(*lines):
    """One page with headings, for small non-strict tests: (x1, text) pairs."""
    return [cap.Page([cap.Line(t, float(x)) for x, t in lines], 333.0, 390.0)]


def amounts(rows):
    return [(r["credit"], r["debit"]) for r in rows]


class Behaviour(unittest.TestCase):
    def test_clean_statement(self):
        s = cap.parse_pages(load())
        self.assertEqual(s.date, date(2025, 4, 21))
        self.assertEqual([r["posting_date"] for r in s.rows],
                         ["2025-03-28", "2025-04-02", "2025-04-04",
                          "2025-04-10", "2025-04-12"])
        self.assertEqual(amounts(s.rows),
                         [("100.00", ""), ("", "12.50"), ("", "3.20"),
                          ("", "25.00"), ("5.00", "")])
        self.assertEqual(s.rows[1]["description"], "SHOP LONDON")
        self.assertEqual(s.rows[1]["transaction_date"], "2025-04-01")
        self.assertEqual(s.rows[0]["transaction_date"], "")
        self.assertEqual((s.paid_in, s.paid_out, s.opening, s.closing),
                         (Decimal("105.00"), Decimal("40.70"),
                          Decimal("200.00"), Decimal("135.70")))

    def test_refund_is_a_credit_by_column(self):
        rows = cap.parse_pages(load()).rows
        self.assertEqual(rows[4]["description"], "REFUND SHOP")
        self.assertEqual(amounts(rows)[4], ("5.00", ""))

    def test_fixture_has_a_separate_boilerplate_page(self):
        self.assertEqual(len(load()), 3)

    def test_totals_and_balance_lines_are_not_rows(self):
        rows = cap.parse_pages(load()).rows
        self.assertEqual(len(rows), 5)

    def test_december_rows_on_a_january_statement(self):
        s = cap.parse_pages(mini(
            (0, "Statement date 21 Jan 25"),
            (390, "28 Dec SHOP on 27 Dec 9.99")), strict=False)
        self.assertEqual(s.rows[0]["posting_date"], "2024-12-28")
        self.assertEqual(s.rows[0]["transaction_date"], "2024-12-27")

    def test_alternative_statement_date_patterns(self):
        for head in ("Available to spend as at 21/04/25", "as at 21/04/25"):
            s = cap.parse_pages(mini((0, head), (390, "02 Apr SHOP 1.00")),
                                strict=False)
            self.assertEqual(s.date, date(2025, 4, 21))

    def test_no_statement_date_is_an_error(self):
        with self.assertRaises(cap.StatementError):
            cap.parse_pages(mini((390, "02 Apr SHOP 1.00")), strict=False)

    def test_non_month_word_is_not_a_transaction(self):
        text = clean_text() + "\n0|12 Pay as you go 5.00\n"
        self.assertEqual(len(cap.parse_pages(load(text)).rows), 5)

    def test_negative_balances(self):
        # credit balance: -200.00 + 40.70 - 105.00 = -264.30
        text = (clean_text()
                .replace("0|Previous Balance 200.00",
                         "0|Previous Balance -200.00")
                .replace("0|NEW CLOSING BALANCE £135.70",
                         "0|NEW CLOSING BALANCE -£264.30"))
        s = cap.parse_pages(load(text))
        self.assertEqual(s.opening, Decimal("-200.00"))
        self.assertEqual(s.closing, Decimal("-264.30"))

    def test_page_one_summary_balance_is_ignored(self):
        # page 1 prints "Previous balance" (lower-case b) in its summary box
        text = clean_text().replace(
            "0|Page 1 of 2", "0|Page 1 of 2\n0|Previous balance £999.99")
        s = cap.parse_pages(load(text))
        self.assertEqual(s.opening, Decimal("200.00"))
        
class Strictness(unittest.TestCase):
    def fails(self, text):
        with self.assertRaises(cap.StatementError) as cm:
            cap.parse_pages(load(text))
        return str(cm.exception)

    def test_unmatched_transaction_like_line_is_an_error(self):
        self.fails(clean_text() + "\n390|12 Apr SHOP WITH NO AMOUNT\n")

    def test_error_message_has_no_statement_text(self):
        msg = self.fails(clean_text() + "\n390|12 Apr SECRETSHOP\n")
        self.assertNotIn("SECRETSHOP", msg)

    def test_paid_in_total_mismatch(self):
        self.fails(clean_text().replace("105.00 40.70", "106.00 40.70"))

    def test_paid_out_total_mismatch(self):
        self.fails(clean_text().replace("105.00 40.70", "105.00 41.70"))

    def test_totals_in_the_wrong_order_are_rejected(self):
        self.fails(clean_text().replace("105.00 40.70", "40.70 105.00"))

    def test_missing_totals_line(self):
        self.fails(clean_text().replace("0|21 Apr STATEMENT TOTALS 105.00 40.70", ""))

    def test_missing_previous_balance(self):
        self.fails(clean_text().replace("0|Previous Balance 200.00", ""))

    def test_missing_closing_balance(self):
        self.fails(clean_text().replace("0|NEW CLOSING BALANCE £135.70", ""))

    def test_balance_mismatch(self):
        self.fails(clean_text().replace("£135.70", "£136.70"))

    def test_refund_printed_in_the_debit_column_fails_totals(self):
        self.fails(clean_text().replace("333|12 Apr REFUND", "390|12 Apr REFUND"))

    def test_amount_not_under_a_heading(self):
        msg = self.fails(clean_text().replace("390|10 Apr", "500|10 Apr"))
        self.assertIn("not under a column heading", msg)

    def test_transactions_without_headings(self):
        text = clean_text().replace("#headings 333 390\n0|Page 2", "0|Page 2")
        self.assertIn("heading", self.fails(text))

    def test_dropping_the_minus_sign_fails_the_balance_check(self):
        text = (clean_text()
                .replace("0|Previous Balance 200.00",
                         "0|Previous Balance -200.00")
                .replace("0|NEW CLOSING BALANCE £135.70",
                         "0|NEW CLOSING BALANCE £264.30"))
        self.fails(text)

class Chain(unittest.TestCase):
    def test_chain(self):
        a = cap.parse_pages(load())
        b = a._replace(date=date(2025, 5, 21), opening=a.closing)
        cap.check_chain([("a", a), ("b", b)])           # no error
        c = b._replace(opening=Decimal("1.00"))
        with self.assertRaises(cap.StatementError):
            cap.check_chain([("a", a), ("c", c)])


if __name__ == "__main__":
    unittest.main()
