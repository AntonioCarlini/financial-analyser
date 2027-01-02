"""Tests for statement_ingester/providers/natwest.py. No PDF is needed.

Bad cases are made by editing the clean fixture in memory; `edit()` insists the
text being replaced is present, so a changed fixture cannot silently turn a
"bad" test into a no-op.
"""

import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

import standard_csv
from statement_ingester.providers import natwest as nw

FIXTURES = Path(__file__).parent / "extractors" / "fixtures" / "natwest"
PAGE_MARK = "----- PAGE -----\n"
ACCOUNT = "12345678"
SORT_DIGITS = "010203"


def clean_text():
    return (FIXTURES / "clean_savings.txt").read_text(encoding="utf-8")


def split_pages(text):
    return text.split(PAGE_MARK)[1:]


def edit(text, old, new, count=1):
    assert text.count(old) >= 1, f"fixture no longer contains {old!r}"
    return text.replace(old, new, count)


def parse_text(text):
    return nw.parse_statement(split_pages(text))


def errors_for(text):
    try:
        parse_text(text)
    except nw.StatementError as exc:
        return exc.errors
    raise AssertionError("expected StatementError")


class CleanStatement(unittest.TestCase):
    def setUp(self):
        self.st = parse_text(clean_text())

    def test_identity_and_period(self):
        self.assertEqual(self.st.account_number, ACCOUNT)
        self.assertEqual(self.st.sort_code, "01-02-03")
        self.assertEqual(self.st.period_start, date(2026, 1, 31))
        self.assertEqual(self.st.period_end, date(2026, 2, 27))

    def test_summary(self):
        self.assertEqual(self.st.opening_balance, Decimal("100.00"))
        self.assertEqual(self.st.closing_balance, Decimal("899.75"))
        self.assertEqual(self.st.paid_in, Decimal("1500.00"))
        self.assertEqual(self.st.withdrawn, Decimal("700.25"))

    def test_rows(self):
        r = self.st.rows
        self.assertEqual(len(r), 4)
        self.assertEqual([x.date for x in r],
                         [date(2026, 2, 1), date(2026, 2, 1),
                          date(2026, 2, 10), date(2026, 2, 27)])
        self.assertEqual([(x.credit, x.debit) for x in r],
                         [(Decimal("1000.00"), 0), (0, Decimal("200.25")),
                          (Decimal("500.00"), 0), (0, Decimal("500.00"))])
        self.assertEqual([x.balance for x in r],
                         [Decimal("1100.00"), Decimal("899.75"),
                          Decimal("1399.75"), Decimal("899.75")])

    def test_automated_credit_type(self):
        text = edit(clean_text(), "OnLine Transaction FRIEND ONE",
                    "Automated Credit FRIEND ONE")
        st = parse_text(text)
        self.assertEqual([r.tx_type for r in st.rows],
                         ["OnLine Transaction", "OnLine Transaction",
                          "Automated Credit", "OnLine Transaction"])
        self.assertEqual(st.rows[2].description, "FRIEND ONE GIFT FP 10/02/26 09 1234567890123458 0X")
        self.assertEqual(st.rows[2].credit, Decimal("500.00"))

    def test_interest_row(self):
        text = edit(clean_text(), "OnLine Transaction FRIEND ONE\n               GIFT FP 10/02/26 09 1234567890123458  0X",
                    "Interest 10FEB GRS 12345678\n               ")
        st = parse_text(text)
        row = st.rows[2]
        self.assertEqual(row.tx_type, "Interest")
        self.assertEqual(row.description, "10FEB GRS")      # account number dropped
        self.assertEqual(row.credit, Decimal("500.00"))

    def test_undated_row_inherits_previous_date(self):
        self.assertEqual(self.st.rows[1].date, self.st.rows[0].date)

    def test_type_and_wrapped_description(self):
        self.assertEqual({x.tx_type for x in self.st.rows}, {"OnLine Transaction"})
        self.assertEqual(
            self.st.rows[0].description,
            "EXAMPLE EMPLOYER LTD PAYROLL FEB REF 0001 FP 31/01/26 10 "
            "1234567890123456 0X",
        )

    def test_single_line_transaction(self):
        self.assertTrue(self.st.rows[3].description.startswith("FRIEND TWO REPAY"))

    def test_footer_text_is_not_a_transaction(self):
        self.assertEqual(len(self.st.rows), 4)


class BadStatements(unittest.TestCase):
    def assertFails(self, text, fragment):
        errs = errors_for(text)
        self.assertTrue(any(fragment in e for e in errs), errs)
        for e in errs:                     # privacy: nothing identifying
            self.assertNotIn(ACCOUNT, e)
            self.assertNotIn("01-02-03", e)

    def test_amount_does_not_match_balance(self):
        self.assertFails(edit(clean_text(), "1,100.00", "1,101.00"),
                         "does not match the change in balance")

    def test_unknown_type(self):
        text = edit(clean_text(), "OnLine Transaction EXAMPLE SHOP LTD",
                    "Mystery Payment EXAMPLE SHOP LTD")
        errs = errors_for(text)
        self.assertTrue(any("unrecognised transaction type" in e for e in errs))
        self.assertTrue(any("XXXXXXX XXXXXXX" in e for e in errs), errs)
        self.assertFalse(any("Mystery" in e for e in errs))

    def test_unknown_type_cleartext_when_not_masking(self):
        text = edit(clean_text(), "OnLine Transaction EXAMPLE SHOP LTD",
                    "Mystery Payment EXAMPLE SHOP LTD")
        with self.assertRaises(nw.StatementError) as cm:
            nw.parse_statement(split_pages(text), mask_quotes=False)
        errs = cm.exception.errors
        self.assertTrue(any("Mystery Payment" in e for e in errs), errs)
        for e in errs:
            self.assertNotIn(ACCOUNT, e)

    def _interest(self, description):
        return edit(clean_text(), "OnLine Transaction FRIEND ONE\n               GIFT FP 10/02/26 09 1234567890123458  0X",
                    f"Interest {description}\n               ")

    def test_interest_wrong_account_number(self):
        self.assertFails(self._interest("10FEB GRS 87654321"),
                         "Interest description is not")

    def test_interest_without_account_number(self):
        self.assertFails(self._interest("10FEB GRS"), "Interest description is not")

    def test_interest_not_gross(self):
        self.assertFails(self._interest("10FEB NET 12345678"),
                         "Interest description is not")

    def test_interest_bad_month(self):
        self.assertFails(self._interest("10FOO GRS 12345678"),
                         "Interest description is not")

    def test_paid_in_total_mismatch(self):
        self.assertFails(edit(clean_text(), "£1,500.00", "£1,500.01"),
                         "sum of credits differs from Paid In")

    def test_withdrawn_total_mismatch(self):
        self.assertFails(edit(clean_text(), "£700.25", "£700.26"),
                         "sum of debits differs from Withdrawn")

    def test_new_balance_mismatch(self):
        self.assertFails(edit(clean_text(), "£899.75", "£899.76"),
                         "final balance differs from New Balance")

    def test_previous_balance_mismatch(self):
        self.assertFails(edit(clean_text(), "£100.00", "£100.01"),
                         "differs from Previous Balance")

    def test_brought_forward_date_not_period_start(self):
        self.assertFails(edit(clean_text(), "31 JAN 2026 BROUGHT", "30 JAN 2026 BROUGHT"),
                         "BROUGHT FORWARD date")

    def test_missing_brought_forward(self):
        self.assertFails(edit(clean_text(), "31 JAN 2026 BROUGHT FORWARD", "31 JAN 2026 CARRIED FORWARD"),
                         "does not start with a BROUGHT FORWARD")

    def test_date_outside_period(self):
        self.assertFails(edit(clean_text(), "27 FEB OnLine", "28 FEB OnLine"),
                         "date is not inside the statement period")

    def test_date_goes_backwards(self):
        self.assertFails(edit(clean_text(), "27 FEB OnLine", "05 FEB OnLine"),
                         "date goes backwards")

    def test_second_table_page(self):
        pages = split_pages(clean_text())
        hdr = "        Date   Description                       Paid In(£) Withdrawn(£) Balance(£)\n"
        pages[1] = pages[1] + hdr
        with self.assertRaises(nw.StatementError) as cm:
            nw.parse_statement(pages)
        self.assertTrue(any("more than one page" in e for e in cm.exception.errors))

    def test_missing_page(self):
        pages = split_pages(clean_text())
        del pages[1]
        with self.assertRaises(nw.StatementError) as cm:
            nw.parse_statement(pages)
        self.assertTrue(any("page numbering" in e for e in cm.exception.errors))

    def test_account_differs_between_pages(self):
        pages = split_pages(clean_text())
        pages[2] = pages[2].replace(ACCOUNT, "87654321")
        with self.assertRaises(nw.StatementError) as cm:
            nw.parse_statement(pages)
        errs = cm.exception.errors
        self.assertTrue(any("account details differ" in e for e in errs))
        for e in errs:
            self.assertNotIn("87654321", e)
            self.assertNotIn(ACCOUNT, e)

    def test_transaction_like_line_on_boilerplate_page(self):
        pages = split_pages(clean_text())
        pages[1] += "        05 MAR SOMETHING 12.50 1,000.00\n"
        with self.assertRaises(nw.StatementError) as cm:
            nw.parse_statement(pages)
        self.assertTrue(any("looks like a transaction" in e for e in cm.exception.errors))

    def test_unfinished_transaction_before_new_balance(self):
        # last row loses its amount/balance, so the table ends mid-transaction
        text = edit(clean_text(), "  0X  500.00  899.75", "  0X")
        self.assertFails(text, "not a complete transaction")

    def test_no_period(self):
        text = edit(clean_text(), "Period Covered", "Period Cover")
        self.assertFails(text, "Period Covered")

    def test_first_row_undated(self):
        text = edit(clean_text(), "01 FEB OnLine Transaction EXAMPLE EMPLOYER",
                    "   OnLine Transaction EXAMPLE EMPLOYER")
        self.assertFails(text, "no date")


class DateInference(unittest.TestCase):
    def test_across_new_year(self):
        s, e = date(2025, 12, 28), date(2026, 1, 27)
        self.assertEqual(nw.infer_date(31, "DEC", s, e), date(2025, 12, 31))
        self.assertEqual(nw.infer_date(2, "JAN", s, e), date(2026, 1, 2))

    def test_outside_period(self):
        s, e = date(2025, 12, 28), date(2026, 1, 27)
        self.assertIsNone(nw.infer_date(15, "FEB", s, e))

    def test_leap_day(self):
        s, e = date(2028, 2, 1), date(2028, 2, 29)
        self.assertEqual(nw.infer_date(29, "FEB", s, e), date(2028, 2, 29))
        s, e = date(2026, 2, 1), date(2026, 2, 28)
        self.assertIsNone(nw.infer_date(29, "FEB", s, e))


# --- building statements for the multi-statement tests -----------------------

def build(period, opening, txs, account=ACCOUNT, sort="01-02  -03"):
    """Page texts for a synthetic statement.  txs = [(day, MON, +/-amount)]."""
    start, end = period
    bal = Decimal(opening)
    credit = debit = Decimal("0")
    out = []
    for day, mon, amt in txs:
        amt = Decimal(amt)
        bal += amt
        if amt > 0:
            credit += amt
            cols = f"{amt:,.2f} {bal:,.2f}"
        else:
            debit += -amt
            cols = f"{-amt:,.2f} {bal:,.2f}"
        out.append(f"        {day:02d} {mon} OnLine Transaction PAYEE FP 01/01/26 10 1234567890123456  0X  {cols}")
    mon = lambda d: f"{d.day:02d} {nw.MONTHS and list(nw.MONTHS)[d.month - 1]} {d.year}"
    page1 = "\n".join([
        "        Account Name             Account No Sort Code Page No",
        f"         ALICE EXAMPLE           {account}  {sort} 1 of 2",
        f"        Period Covered  {mon(start)} to {mon(end)}",
        f"        Previous Balance         £{Decimal(opening):,.2f}",
        f"        Paid In                £{credit:,.2f}",
        f"        Withdrawn                £{debit:,.2f}",
        f"        New Balance              £{bal:,.2f}",
        "        Date   Description                       Paid In(£) Withdrawn(£) Balance(£)",
        f"        {mon(start)} BROUGHT FORWARD                                  {Decimal(opening):,.2f}",
        *out,
        "        National Westminster Bank Plc. Registered in England and Wales.",
    ])
    page2 = "\n".join([
        "        Account Name             Account No Sort Code Page No",
        f"         ALICE EXAMPLE           {account}  {sort} 2 of 2",
        "        Boilerplate text only.",
    ])
    return [page1, page2]


def stmt(period, opening, txs, **kw):
    return nw.parse_statement(build(period, opening, txs, **kw))


class Combine(unittest.TestCase):
    def setUp(self):
        self.a = stmt((date(2026, 3, 28), date(2026, 4, 27)), "100.00",
                      [(30, "MAR", "50.00"), (5, "APR", "-20.00"),
                       (6, "APR", "10.00"), (20, "APR", "-40.00")])
        self.b = stmt((date(2026, 4, 28), date(2026, 5, 27)), "100.00",
                      [(1, "MAY", "5.00")])

    def test_builder_round_trip(self):
        self.assertEqual(len(self.a.rows), 4)
        self.assertEqual(self.a.closing_balance, Decimal("100.00"))

    def test_chain_and_order(self):
        ledger = nw.combine([self.b, self.a])          # given out of order
        self.assertEqual([r.date.day for r in ledger.rows], [30, 5, 6, 20, 1])
        self.assertEqual(ledger.warnings, [])

    def test_tax_year_split(self):
        years = nw.rows_by_tax_year(nw.combine([self.a, self.b]).rows)
        self.assertEqual(sorted(years), ["2025-2026", "2026-2027"])
        self.assertEqual([r.date.day for r in years["2025-2026"]], [30, 5])
        self.assertEqual([r.date.day for r in years["2026-2027"]], [6, 20, 1])

    def test_tax_year_boundary_days(self):
        self.assertEqual(nw.tax_year_label(date(2026, 4, 5)), "2025-2026")
        self.assertEqual(nw.tax_year_label(date(2026, 4, 6)), "2026-2027")

    def test_broken_chain(self):
        b = stmt((date(2026, 4, 28), date(2026, 5, 27)), "101.00", [(1, "MAY", "5.00")])
        with self.assertRaises(nw.StatementError) as cm:
            nw.combine([self.a, b])
        self.assertTrue(any("chain broken" in e for e in cm.exception.errors))

    def test_duplicate_statement(self):
        with self.assertRaises(nw.StatementError) as cm:
            nw.combine([self.a, self.a])
        self.assertTrue(any("overlap or repeat" in e for e in cm.exception.errors))

    def test_different_accounts(self):
        other = stmt((date(2026, 4, 28), date(2026, 5, 27)), "100.00",
                     [(1, "MAY", "5.00")], account="87654321")
        with self.assertRaises(nw.StatementError) as cm:
            nw.combine([self.a, other])
        text = " ".join(cm.exception.errors)
        self.assertIn("more than one account", text)
        self.assertNotIn("87654321", text)
        self.assertNotIn(ACCOUNT, text)

    def test_gap_is_a_warning(self):
        c = stmt((date(2026, 6, 20), date(2026, 7, 27)), "105.00", [(21, "JUN", "1.00")])
        ledger = nw.combine([self.a, self.b, c])
        self.assertEqual(len(ledger.warnings), 1)


class CsvOutput(unittest.TestCase):
    def convert(self, newest_first=True):
        a = stmt((date(2026, 3, 28), date(2026, 4, 27)), "100.00",
                 [(30, "MAR", "50.00"), (5, "APR", "-20.00")])
        ledger = nw.combine([a])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "out.csv")
            nw.write_csv(path, ledger.sort_code, ledger.account_number, ledger.rows,
                         newest_first)
            return standard_csv.read(path)

    def test_standard_layout(self):
        first, second = self.convert()
        self.assertEqual((first["date"], second["date"]),
                         (date(2026, 3, 30), date(2026, 4, 5)))  # oldest first
        self.assertEqual((first["amount"], second["amount"]),
                         (Decimal("50.00"), Decimal("-20.00")))
        self.assertEqual(second["balance"], Decimal("130.00"))
        self.assertEqual((first["sort_code"], first["account_ref"]),
                         ("01-02-03", ACCOUNT))
        self.assertEqual((first["source"], first["type"], first["kind"]),
                         ("natwest-pdf", "OnLine Transaction", "transfer"))

    def test_source_line_follows_the_old_file(self):
        self.assertEqual([r["source_line"] for r in self.convert()], [3, 2])
        self.assertEqual([r["source_line"] for r in self.convert(False)], [2, 3])

    def test_empty_description_uses_the_type(self):
        row = nw.Row(date(2026, 2, 2), "Interest", "", Decimal(0), Decimal(1), Decimal(1))
        converted = nw.standard_rows("01-02-03", ACCOUNT, [row])
        self.assertEqual(converted[0]["description"], "Interest")


def mkstmt(start, end, opening, closing):
    return nw.Statement("11-22-33", "12345678", start, end, Decimal(opening),
                        Decimal(closing), Decimal(0), Decimal(0), [])


class Coverage(unittest.TestCase):
    A = mkstmt(date(2026, 1, 31), date(2026, 2, 27), "10.00", "20.00")

    def test_contiguous_and_chained_is_clean(self):
        b = mkstmt(date(2026, 2, 28), date(2026, 4, 2), "20.00", "5.00")
        led = nw.combine([b, self.A])
        self.assertEqual((led.warnings, led.gaps), ([], []))

    def test_gap_is_a_warning_not_an_error(self):
        b = mkstmt(date(2026, 4, 3), date(2026, 5, 1), "99.00", "5.00")
        led = nw.combine([self.A, b])
        self.assertEqual(led.gaps, [(date(2026, 2, 28), date(2026, 4, 2))])
        self.assertIn("MISSING COVERAGE", led.warnings[0])

    def test_contiguous_but_balance_differs_is_an_error(self):
        b = mkstmt(date(2026, 2, 28), date(2026, 4, 2), "21.00", "5.00")
        with self.assertRaises(nw.StatementError):
            nw.combine([self.A, b])

    def test_overlap_and_repeat_are_errors(self):
        for b in (mkstmt(date(2026, 2, 27), date(2026, 4, 2), "20.00", "5.00"),
                  mkstmt(date(2026, 1, 31), date(2026, 2, 27), "10.00", "20.00")):
            with self.assertRaises(nw.StatementError):
                nw.combine([self.A, b])

    def test_year_coverage(self):
        led = nw.combine([self.A])
        w = nw.year_coverage(led, "2025-2026")
        self.assertEqual(len(w), 2)
        self.assertTrue(any("coverage starts 31 Jan 2026" in x for x in w))
        self.assertTrue(any("coverage ends 27 Feb 2026" in x for x in w))

    def test_tax_year_argument(self):
        self.assertEqual(nw._tax_year_arg("all"), "all")
        for bad in ("2025-2027", "2025", "x"):
            with self.assertRaises(Exception):
                nw._tax_year_arg(bad)


class SafeWrite(unittest.TestCase):
    def test_writes_and_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.csv"
            nw.safe_write(p, "x\r\n1\r\n")
            self.assertEqual(nw.count_rows(p), 1)
            self.assertEqual([f.name for f in Path(d).iterdir()], ["a.csv"])

    def test_read_only_file_is_refused_and_unchanged(self):
        if os.geteuid() == 0:
            self.skipTest("mode bits mean nothing to root")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.csv"
            p.write_text("old")
            p.chmod(stat.S_IRUSR)
            with self.assertRaises(PermissionError):
                nw.safe_write(p, "new")
            self.assertEqual(p.read_text(), "old")
            p.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_count_rows_missing_file(self):
        self.assertIsNone(nw.count_rows(Path("/nonexistent/x.csv")))

class CheckMode(unittest.TestCase):
    def run_check(self, *extra):
        row = nw.Row(date(2026, 2, 2), "Interest", "x", Decimal(0),
                     Decimal("1.00"), Decimal("11.00"))
        st = nw.Statement("11-22-33", "12345678", date(2026, 1, 31),
                          date(2026, 2, 27), Decimal("10.00"), Decimal("11.00"),
                          Decimal("1.00"), Decimal(0), [row])
        out = io.StringIO()
        with mock.patch.object(nw, "collect_pdfs", return_value=[Path("a.pdf")]), \
             mock.patch.object(nw, "read_pages", return_value=[""]), \
             mock.patch.object(nw, "parse_statement", return_value=st), \
             redirect_stdout(out):
            code = nw.main(["a.pdf", "--check", *extra])
        return code, out.getvalue()

    def test_check_alone_reports_tax_year_coverage(self):
        code, text = self.run_check()
        self.assertEqual(code, 3)
        self.assertIn("2025-2026: coverage starts 31 Jan 2026", text)
        self.assertIn("nothing written", text)
        
if __name__ == "__main__":
    unittest.main()
