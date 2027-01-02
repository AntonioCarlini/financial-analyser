import csv
import io
import re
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
from statement_ingester.providers import capitalone as cap

FIXTURE = Path(__file__).parent / "extractors" / "fixtures" / "capitalone" / "clean.txt"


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
        self.assertEqual(s.rows[1]["description"], "SHOP LONDON on")
        self.assertEqual(s.rows[1]["transaction_date"], "2025-04-01")
        self.assertEqual(s.rows[0]["transaction_date"], "")
        self.assertEqual((s.paid_in, s.paid_out, s.opening, s.closing),
                         (Decimal("105.00"), Decimal("40.70"),
                          Decimal("200.00"), Decimal("135.70")))

    def test_refund_is_a_credit_by_column(self):
        rows = cap.parse_pages(load()).rows
        self.assertEqual(rows[4]["description"], "REFUND SHOP on")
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

    def test_glued_on_is_left_in_description(self):
        s = cap.parse_pages(mini((0, "Statement date 21 Jul 25"),
            (390, "21 Jul MERCH      LOCGBRon 20 Jul     9.99")), strict=False)
        r = s.rows[0]
        self.assertEqual(r["transaction_date"], "2025-07-20")
        self.assertTrue(r["description"].endswith("LOCGBRon"))

    def test_spaced_on_is_left_in_description(self):
        s = cap.parse_pages(mini((0, "Statement date 21 Jul 25"),
            (390, "21 Jul SHOP Wokingham on 20 Jul 9.99")), strict=False)
        self.assertEqual(s.rows[0]["description"], "SHOP Wokingham on")
        self.assertEqual(s.rows[0]["transaction_date"], "2025-07-20")

    def test_any_trailing_date_is_the_transaction_date(self):
        for loc in ("Brixton", "LONDON", "Abingdonon", "Readingon"):
            s = cap.parse_pages(mini((0, "Statement date 21 Jul 25"),
                (390, f"21 Jul SHOP {loc} 20 Jul 9.99")), strict=False)
            self.assertEqual(s.rows[0]["transaction_date"], "2025-07-20")
            self.assertEqual(s.rows[0]["description"], f"SHOP {loc}")

    def test_no_trailing_date_leaves_row_unchanged(self):
        s = cap.parse_pages(mini((0, "Statement date 21 Jul 25"),
            (390, "21 Jul SHOP LOCATION 9.99")), strict=False)
        self.assertEqual(s.rows[0]["transaction_date"], "")
        self.assertEqual(s.rows[0]["description"], "SHOP LOCATION")

    def test_date_after_posting_date_is_left_in_description(self):
        s = cap.parse_pages(mini((0, "Statement date 21 Jul 25"),
            (390, "21 Jul SHOP LOCon 25 Jul 9.99")), strict=False)
        self.assertEqual(s.rows[0]["transaction_date"], "")
        self.assertTrue(s.rows[0]["description"].endswith("25 Jul"))

    def test_date_more_than_45_days_before_posting_is_left_in_description(self):
        s = cap.parse_pages(mini((0, "Statement date 21 Jul 25"),
            (390, "21 Jul SHOP LOCon 01 Jun 9.99")), strict=False)
        self.assertEqual(s.rows[0]["transaction_date"], "")
        self.assertTrue(s.rows[0]["description"].endswith("01 Jun"))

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

class TaxYears(unittest.TestCase):
    def test_boundaries(self):
        for iso, ty in [("2025-04-05", "2024-2025"), ("2025-04-06", "2025-2026"),
                        ("2025-03-28", "2024-2025"), ("2025-12-31", "2025-2026"),
                        ("2026-01-01", "2025-2026"), ("2026-04-05", "2025-2026")]:
            self.assertEqual(cap.tax_year(iso), ty)

    def test_straddling_statement_contributes_to_both_years(self):
        years = cap.split_by_tax_year([cap.parse_pages(load())])
        self.assertEqual(sorted(years), ["2024-2025", "2025-2026"])
        self.assertEqual([r["posting_date"] for r in years["2024-2025"]],
                         ["2025-03-28", "2025-04-02", "2025-04-04"])
        self.assertEqual([r["posting_date"] for r in years["2025-2026"]],
                         ["2025-04-10", "2025-04-12"])

    def test_write_outputs(self):
        years = cap.split_by_tax_year([cap.parse_pages(load())])
        with tempfile.TemporaryDirectory() as d:
            written = cap.write_outputs(years, Path(d) / "out", "CapitalOne", None)
            self.assertEqual([p.name for p, _ in written],
                             ["CapitalOne-2024-2025.csv", "CapitalOne-2025-2026.csv"])
            with open(written[1][0], newline="", encoding="utf-8") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], [f.name for f in standard_csv.FIELDS])
            self.assertEqual(len(rows), 3)
            self.assertEqual(standard_csv.read(written[1][0])[0]["date"], date(2025, 4, 10))

    def test_only_selected_year_is_written(self):
        years = cap.split_by_tax_year([cap.parse_pages(load())])
        with tempfile.TemporaryDirectory() as d:
            written = cap.write_outputs(years, Path(d), "X", {"2025-2026"})
            self.assertEqual([p.name for p, _ in written], ["X-2025-2026.csv"])

    def test_tax_year_argument_must_be_consecutive_years(self):
        self.assertEqual(cap.tax_year_arg("2025-2026"), "2025-2026")
        for bad in ("2025-2027", "2025", "25-26"):
            with self.assertRaises(Exception):
                cap.tax_year_arg(bad)


class Masking(unittest.TestCase):
    def test_mask(self):
        self.assertEqual(cap.mask("2025-08-21.pdf"), "9999-99-99.XXX")
        self.assertEqual(cap.mask("Zoë Núñez 12"), "XXX XXXXX 99")


class ChainDates(unittest.TestCase):
    def test_duplicate_statement_date_is_an_error(self):
        a = cap.parse_pages(load())
        b = a._replace(opening=a.closing)          # chains fine, same date
        with self.assertRaises(cap.StatementError):
            cap.check_chain([("a", a), ("b", b)])

def mk(d, opening="0.00", closing="0.00"):
    return cap.Statement(d, [], Decimal(0), Decimal(0),
                         Decimal(opening), Decimal(closing))


class Coverage(unittest.TestCase):
    def test_monthly_chained_is_clean(self):
        a = mk(date(2025, 4, 21), closing="5.00")
        b = mk(date(2025, 5, 21), opening="5.00")
        self.assertEqual(cap.check_chain([("a", a), ("b", b)]), [])

    def test_gap_with_broken_chain_warns(self):
        a = mk(date(2025, 4, 21), closing="5.00")
        b = mk(date(2025, 6, 21), opening="9.00")
        w = cap.check_chain([("a", a), ("b", b)])
        self.assertIn("MISSING COVERAGE", w[0])
        self.assertIn("chain is broken", w[0])

    def test_gap_with_intact_chain_still_warns(self):
        a = mk(date(2025, 4, 21), closing="5.00")
        b = mk(date(2025, 6, 21), opening="5.00")
        self.assertIn("no net movement", cap.check_chain([("a", a), ("b", b)])[0])

    def test_broken_chain_a_month_apart_is_an_error(self):
        a = mk(date(2025, 4, 21), closing="5.00")
        b = mk(date(2025, 5, 21), opening="9.00")
        with self.assertRaises(cap.StatementError):
            cap.check_chain([("a", a), ("b", b)])

    def test_24th_january_is_not_a_gap(self):
        a = mk(date(2023, 12, 21))
        b = mk(date(2024, 1, 24))
        self.assertEqual(cap.check_chain([("a", a), ("b", b)]), [])

    def test_year_coverage_complete(self):
        sts = [mk(date(2025, 3, 21)), mk(date(2025, 4, 21)), mk(date(2026, 3, 21)),
               mk(date(2026, 4, 21))]
        self.assertEqual(cap.year_coverage(sts, "2025-2026"), [])

    def test_year_coverage_first_statement_start_unknown(self):
        sts = [mk(date(2025, 4, 21)), mk(date(2026, 4, 21))]
        w = cap.year_coverage(sts, "2025-2026")
        self.assertTrue(any("start of coverage unknown" in x for x in w))

    def test_year_coverage_ends_early(self):
        sts = [mk(date(2025, 3, 21)), mk(date(2025, 4, 21)), mk(date(2025, 9, 21))]
        w = cap.year_coverage(sts, "2025-2026")
        self.assertTrue(any("ends 21 Sep 2025" in x for x in w))

    def test_year_with_no_statements(self):
        self.assertIn("no statement covers",
                      cap.year_coverage([mk(date(2025, 4, 21))], "2030-2031")[0])

    def test_tax_year_all_is_accepted(self):
        self.assertEqual(cap.tax_year_arg("all"), "all")


class SafeWrite(unittest.TestCase):
    def test_writes_and_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.csv"
            cap.safe_write(p, "x\r\n1\r\n")
            self.assertEqual(cap.count_rows(p), 1)
            self.assertEqual([f.name for f in Path(d).iterdir()], ["a.csv"])

    def test_read_only_file_is_refused_and_unchanged(self):
        if os.geteuid() == 0:
            self.skipTest("mode bits mean nothing to root")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.csv"
            p.write_text("old")
            p.chmod(stat.S_IRUSR)
            with self.assertRaises(PermissionError):
                cap.safe_write(p, "new")
            self.assertEqual(p.read_text(), "old")
            p.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_shrinking_is_refused_unless_forced(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.csv"
            cap.safe_write(p, "revision,\r\n1\r\n2\r\n3\r\n")
            problems, _ = cap.check_targets([(p, 2)], force=False)
            self.assertEqual(len(problems), 1)
            self.assertEqual(cap.check_targets([(p, 2)], force=True)[0], [])
            self.assertEqual(cap.check_targets([(p, 3)], force=False)[0], [])


class MainModes(unittest.TestCase):
    def run_main(self, statements, *args):
        pairs = list(zip(["a.pdf", "b.pdf"], statements))
        it = iter(s for _, s in pairs)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(Path, "is_file", return_value=True), \
             mock.patch.object(cap, "extract_transactions",
                               side_effect=lambda p: next(it)), \
             redirect_stdout(out), mock.patch("sys.stderr", err):
            code = cap.main([n for n, _ in pairs] + list(args))
        return code, out.getvalue(), err.getvalue()

    def stmts(self, gap=False):
        row = {"statement_date": date(2025, 4, 21), "posting_date": "2025-04-10",
               "transaction_date": "", "description": "x",
               "credit": "", "debit": "1.00"}
        a = cap.Statement(date(2025, 4, 21), [row], Decimal(0), Decimal(1),
                          Decimal(0), Decimal(1))
        b = cap.Statement(date(2025, 7 if gap else 5, 21), [], Decimal(0),
                          Decimal(0), Decimal(1), Decimal(1))
        return [a, b]

    def test_output_dash_keeps_stdout_clean(self):
        code, out, err = self.run_main(self.stmts(), "--output", "-")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("revision,"))
        self.assertIn("transactions, OK", err)

    def test_gap_writes_and_exits_3(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "all.csv"
            code, out, _ = self.run_main(self.stmts(gap=True), "--output", str(f))
            self.assertEqual(code, 3)
            self.assertIn("MISSING COVERAGE", out)
            self.assertEqual(cap.count_rows(f), 1)

    def test_check_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = self.run_main(self.stmts(), "--check")
            self.assertIn("nothing written", out)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_integrity_failure_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "all.csv"
            a, b = self.stmts()
            b = b._replace(opening=Decimal(9))      # a month apart, chain broken
            code, out, _ = self.run_main([a, b], "--output", str(f))
            self.assertEqual(code, 1)
            self.assertFalse(f.exists())


class StandardOutput(unittest.TestCase):
    def convert(self, newest_first=False):
        rows = cap.parse_pages(load()).rows
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "out.csv")
            cap.safe_write(path, cap.render_csv(rows, newest_first, "card-1"))
            return standard_csv.read(path)

    def test_mapping(self):
        rows = self.convert()
        self.assertEqual([r["amount"] for r in rows],
                         [Decimal(x) for x in ("100.00", "-12.50", "-3.20", "-25.00", "5.00")])
        self.assertEqual(rows[1]["transaction_date"], date(2025, 4, 1))
        self.assertIsNone(rows[0]["transaction_date"])
        self.assertEqual(rows[0]["statement_date"], date(2025, 4, 21))
        self.assertEqual({(r["account_ref"], r["type"]) for r in rows},
                         {("card-1", "CAPITAL_ONE")})
        self.assertIn("balance", rows[0].unsupported)
        self.assertEqual([r["source_line"] for r in rows], [2, 3, 4, 5, 6])

    def test_date_stays_in_description(self):
        rows = self.convert()
        self.assertEqual(rows[1]["description"], "SHOP LONDON on 01 Apr")
        self.assertEqual(rows[1]["transaction_date"], date(2025, 4, 1))
        self.assertIsNone(rows[0]["transaction_date"])
        self.assertEqual(rows[0]["description"],
                         cap.parse_pages(load()).rows[0]["description"])

    def test_newest_first_changes_only_source_line(self):
        rows = self.convert(newest_first=True)
        self.assertEqual([r["source_line"] for r in rows], [6, 5, 4, 3, 2])
        self.assertEqual(rows[0]["date"], date(2025, 3, 28))

    def test_old_format_file_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "CapitalOne-2025-2026.csv")
            path.write_text("statement_date,posting_date\n")
            problems, _ = cap.check_targets([(path, 5)], force=True)
        self.assertIn("not a standard CSV", problems[0])


if __name__ == "__main__":
    unittest.main()
