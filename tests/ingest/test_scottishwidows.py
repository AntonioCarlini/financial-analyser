"""Scottish Widows contract notes: explicit checks that complement the golden tests.

The golden/contract tests in test_parsers.py pin the whole output; these state the rules
(signs, time zones, what is rejected and why) so a change in them is visible on its own.
"""
import unittest
from decimal import Decimal as D
from pathlib import Path

from statement_ingester.discovery import ContractNoteDiscoverer
from statement_ingester.providers.scottishwidows import ScottishWidowsContractNoteParser, isin_ok

FIXTURES = Path(__file__).parent / "fixtures" / "scottishwidows"
parse = ScottishWidowsContractNoteParser.parse_text


def text(name):
    return (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")


def problems(doc):
    return list(doc.warnings) + [w for a in doc.accounts for w in a.warnings]


class CleanNotes(unittest.TestCase):
    def test_both_sections(self):
        doc = parse(text("both_sections"))
        self.assertEqual(problems(doc), [])
        self.assertEqual(doc.source_type, "contract_note")
        (acct,) = doc.accounts
        self.assertEqual((acct.account_type, acct.account_ref, acct.currency), ("PENSION", "TS1234567", "GBP"))
        self.assertEqual(acct.scheme, "Example Group Pension Scheme")
        self.assertEqual(acct.notes, [])
        self.assertIsNone(acct.as_of)                    # transactions only: no snapshot
        buy, sell = acct.transactions
        self.assertEqual((buy.kind, buy.raw_type, buy.external_id), ("buy", "Buy", "100000001"))
        self.assertEqual((buy.isin, buy.instrument_name), ("GB00TESTAAA0", "Example Global Equity Fund 3"))
        self.assertEqual((buy.quantity, buy.price, buy.fees, buy.amount), (D("12.3456"), D("1.2345"), D("0.15"), D("-15.24")))
        self.assertEqual((buy.price_currency, buy.currency), ("GBP", "GBP"))
        self.assertEqual((sell.kind, sell.quantity, sell.amount, sell.fees), ("sell", D("-11.0000"), D("14.20"), D("0.10")))

    def test_transaction_time_is_uk_local_time_stored_as_utc(self):
        summer = parse(text("both_sections")).accounts[0].transactions[0]
        self.assertEqual(summer.timestamp, "2022-10-21T17:50:00Z")       # BST
        winter = parse(text("multi_row")).accounts[0].transactions[0]
        self.assertEqual(winter.timestamp, "2022-12-21T18:50:00Z")       # GMT

    def test_either_section_alone(self):
        self.assertEqual([t.kind for t in parse(text("buy_only")).accounts[0].transactions], ["buy"])
        self.assertEqual([t.kind for t in parse(text("sell_only")).accounts[0].transactions], ["sell"])

    def test_several_rows_and_thousands_separators(self):
        doc = parse(text("multi_row"))
        self.assertEqual(problems(doc), [])
        txs = doc.accounts[0].transactions
        self.assertEqual([t.kind for t in txs], ["buy", "buy", "sell", "sell"])
        self.assertEqual(txs[0].quantity, D("2345.6789"))
        self.assertEqual(txs[0].amount, D("-2895.74"))
        self.assertEqual(txs[3].quantity, D("-1000.0000"))
        self.assertEqual(doc.accounts[0].notes, [])

    def test_a_covering_letter_and_other_pages_are_ignored_with_a_note(self):
        plain = parse(text("both_sections")).accounts[0]
        doc = parse(text("notes_covering_letter"))
        self.assertEqual(problems(doc), [])
        (acct,) = doc.accounts
        self.assertEqual(acct.transactions, plain.transactions)
        self.assertEqual((acct.account_ref, acct.scheme), (plain.account_ref, plain.scheme))
        self.assertEqual(acct.notes, ["2 other page(s) ignored: no contract-note content"])

    def test_the_letter_may_follow_or_precede_the_note(self):
        parts = text("notes_covering_letter").split("--- page break ---")
        reordered = "\n--- page break ---\n".join(x.strip("\n") for x in (parts[2], parts[0], parts[1]))
        self.assertEqual(problems(parse(reordered)), [])

    def test_a_long_note_continues_onto_a_second_page(self):
        one, two = parse(text("multi_row")), parse(text("continued_on_second_page"))
        self.assertEqual(problems(two), [])
        self.assertEqual(two.accounts[0].transactions, one.accounts[0].transactions)
        self.assertEqual(len(two.accounts[0].transactions), 4)
        self.assertEqual(two.accounts[0].notes, [])          # a continuation is part of the note

    def test_the_please_note_heading_can_end_one_page_and_its_text_start_the_next(self):
        t = text("multi_row").replace("Please note:\n", "Please note:\n--- page break ---\n")
        self.assertEqual(problems(parse(t)), [])

    def test_table_rows_may_run_onto_the_next_page(self):
        lines = text("multi_row").split("\n")
        i = next(n for n, ln in enumerate(lines) if ln.startswith("100000013"))
        spilled = "\n".join(lines[:i] + ["--- page break ---"] + lines[i:])
        doc = parse(spilled)
        self.assertEqual(problems(doc), [])
        self.assertEqual(len(doc.accounts[0].transactions), 4)

    def test_letter_before_and_footnote_after_a_continued_note(self):
        doc = parse(text("notes_letter_then_note_continued_then_footnote"))
        self.assertEqual(problems(doc), [])
        self.assertEqual(len(doc.accounts[0].transactions), 4)
        self.assertEqual(doc.accounts[0].notes, ["2 other page(s) ignored: no contract-note content"])

    def test_extra_text_message_shows_only_the_shape(self):
        (m,) = problems(parse(text("bad_footer_on_continuation_page")))
        self.assertIn("XXXX 9 XX 9", m)
        self.assertNotIn("Page 2 of 2", m)

    def test_a_note_with_no_sections_is_accepted_and_empty(self):
        doc = parse(text("empty_note"))
        self.assertEqual(problems(doc), [])
        (acct,) = doc.accounts
        self.assertEqual((acct.account_type, acct.account_ref, acct.scheme), ("PENSION", "TS1234567", "Example Group Pension Scheme"))
        self.assertEqual((acct.transactions, acct.notes), ([], []))
        self.assertIsNone(acct.as_of)

    def test_an_empty_note_still_needs_its_please_note_text(self):
        broken = text("empty_note").split("Please note:")[0]
        self.assertTrue(problems(parse(broken)))

    def test_price_in_pence_is_recognised_by_arithmetic(self):
        (t,) = parse(text("pence_price")).accounts[0].transactions
        self.assertEqual(t.price_currency, "GBX")

    def test_indentation_and_blank_lines_do_not_matter(self):
        spaced = "\n\n".join("      " + ln.replace(" ", "   ") for ln in text("both_sections").splitlines())
        self.assertEqual(parse(spaced).accounts[0].transactions, parse(text("both_sections")).accounts[0].transactions)


class SoftNotes(unittest.TestCase):
    def test_isin_check_digit_and_arithmetic_are_notes_not_rejections(self):
        doc = parse(text("notes_isin_and_arithmetic"))
        self.assertEqual(problems(doc), [])
        notes = doc.accounts[0].notes
        self.assertEqual(len(doc.accounts[0].transactions), 2)
        self.assertTrue(any("ISIN check digit" in n and "row 1" in n for n in notes), notes)
        self.assertTrue(any("does not match the amount" in n and "row 2" in n for n in notes), notes)

    def test_isin_check(self):
        self.assertTrue(isin_ok("US0378331005"))
        self.assertTrue(isin_ok("GB00B03MLX29"))
        self.assertFalse(isin_ok("GB00B03MLX28"))


class Rejections(unittest.TestCase):
    CASES = {
        "bad_two_notes": "2 pages start a contract note",
        "bad_data_on_other_page": "holds buy or sell transactions",
        "bad_buy_sentence_on_other_page": "holds buy or sell transactions",
        "bad_footer_on_continuation_page": "unexpected text after",
        "bad_not_a_contract_note": "not a Scottish Widows contract note",
        "bad_no_membership_number": "Membership number",
        "bad_no_scheme_line": "scheme name",
        "bad_wrapped_fund_name": "unrecognised line",
        "bad_unparsable_row": "unrecognised line",
        "bad_unknown_heading": "column headings",
        "bad_placed_date_differs": "different date",
        "bad_sections_dated_differently": "dated differently",
        "bad_other_product": "unrecognised line",
        "bad_missing_please_note": "Please note",
        "bad_text_after_notes": "unexpected text after",
        "bad_duplicate_section": "two buy sections",
        "bad_section_without_rows": "no rows",
    }

    def test_each_is_rejected_for_its_own_reason(self):
        for name, fragment in self.CASES.items():
            with self.subTest(name):
                found = problems(parse(text(name)))
                self.assertTrue(found, f"{name} was accepted")
                self.assertTrue(any(fragment in p for p in found), (fragment, found))

    def test_every_bad_fixture_is_covered_here(self):
        on_disk = {p.stem for p in FIXTURES.glob("bad_*.txt")}
        self.assertEqual(on_disk, set(self.CASES))

    def test_a_rejected_note_stores_nothing(self):
        for name in self.CASES:
            with self.subTest(name):
                for acct in parse(text(name)).accounts:
                    self.assertTrue(acct.warnings)

    def test_messages_do_not_quote_the_note(self):
        secrets = ("Example Global Equity", "TS1234567", "100000001", "GB00TEST", "TESTPERSON",
                   "Example Group Pension", "15.24")
        for name in self.CASES:
            with self.subTest(name):
                for message in problems(parse(text(name))):
                    for s in secrets:
                        self.assertNotIn(s, message)

    def test_a_page_with_no_text_is_ignored_not_a_rejection(self):
        doc = parse(text("both_sections") + "--- page break ---\n")
        self.assertEqual(problems(doc), [])
        self.assertEqual(len(doc.accounts[0].transactions), 2)
        self.assertEqual(doc.accounts[0].notes, ["1 other page(s) ignored: no contract-note content"])


class Discovery(unittest.TestCase):
    d = ContractNoteDiscoverer()

    def test_names(self):
        for ok in ("2022-10-21-Contract-Note.pdf", "2024-11-22-Contract-Note-1.pdf"):
            self.assertIsNotNone(self.d.classify(Path(ok))[0], ok)
        for no in ("2023-08-23 Scottish Widows - Contract Note.pdf", "Contract-Note.pdf", "x.csv"):
            sf, reason = self.d.classify(Path(no))
            self.assertIsNone(sf, no)
            self.assertTrue(reason)


if __name__ == "__main__":
    unittest.main()
