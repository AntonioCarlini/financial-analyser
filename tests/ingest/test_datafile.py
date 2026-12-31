"""Tests for statement_ingester.datafile (loader and validator for the data file).

Everything uses synthetic empty files in a temporary directory: the loader
only expands globs, so no statement contents are needed.
"""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from statement_ingester.datafile import DataFileError, load_data_file

TYPES = {
    "freetrade-statement",
    "trading212-activity-statement",
    "investengine-cash-statement",
}

GOOD = """\
store: out/store
people:
  AB:
    accounts:
      - name: Freetrade GIA
        account_type: GIA
        account_ref: ACC-123
        opened: 2023-06-01
        sources:
          - type: freetrade-statement
            files: freetrade/GIA-Statement-*.pdf
      - name: Trading 212 ISA
        account_type: ISA
        sources:
          - type: trading212-activity-statement
            files: trading-212/Activity-Statement-*.pdf
      - name: InvestEngine ISA
        account_type: ISA
        sources:
          - type: investengine-cash-statement
            files: investengine/*.csv
"""

FILES = [
    "freetrade/GIA-Statement-2024-01.pdf",
    "freetrade/GIA-Statement-2024-02.pdf",
    "trading-212/Activity-Statement-2024.pdf",
    "investengine/cash.csv",
]


class DataFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "finance"
        for rel in FILES:
            f = self.root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("")
        self.path = self.root / "ingest.yaml"

    def load(self, text=GOOD):
        self.path.write_text(text, encoding="utf-8")
        return load_data_file(self.path, TYPES)

    def problems(self, text):
        with self.assertRaises(DataFileError) as cm:
            self.load(text)
        return cm.exception.problems

    def assertProblem(self, text, fragment):
        found = self.problems(text)
        self.assertTrue(any(fragment in p for p in found), f"{fragment!r} not in {found}")

    # ---- the good case -------------------------------------------------
    def test_good_file(self):
        df = self.load()
        self.assertEqual(df.store_prefix, "AB")
        self.assertEqual(df.store_dir, self.root.resolve() / "out/store")
        self.assertEqual([a.name for a in df.accounts],
                         ["Freetrade GIA", "Trading 212 ISA", "InvestEngine ISA"])
        ft = df.accounts[0]
        self.assertEqual((ft.person, ft.account_type, ft.account_ref), ("AB", "GIA", "ACC-123"))
        self.assertEqual(ft.opened, date(2023, 6, 1))
        self.assertIsNone(ft.closed)
        self.assertEqual([f.name for f in ft.sources[0].files],
                         ["GIA-Statement-2024-01.pdf", "GIA-Statement-2024-02.pdf"])

    def test_paths_are_relative_to_the_file_not_the_cwd(self):
        import os
        old = os.getcwd()
        os.chdir(tempfile.gettempdir())
        try:
            df = self.load()
        finally:
            os.chdir(old)
        self.assertEqual(len(df.accounts[1].sources[0].files), 1)

    def test_sipp_normalised_and_files_as_list(self):
        text = GOOD.replace("account_type: GIA", "account_type: SIPP").replace(
            "files: freetrade/GIA-Statement-*.pdf",
            "files:\n              - freetrade/GIA-Statement-2024-01.pdf\n"
            "              - freetrade/GIA-Statement-2024-02.pdf")
        df = self.load(text)
        self.assertEqual(df.accounts[0].account_type, "PENSION")
        self.assertEqual(len(df.accounts[0].sources[0].files), 2)

    def test_two_people_need_a_prefix(self):
        two = GOOD + """\
  CD:
    accounts:
      - name: Freetrade GIA
        account_type: GIA
        sources:
          - type: freetrade-statement
            files: freetrade/GIA-Statement-2024-02.pdf
"""
        # the same file under two people is also a duplicate; use a copy
        (self.root / "freetrade/CD-Statement-2024-02.pdf").write_text("")
        two = two.replace("files: freetrade/GIA-Statement-2024-02.pdf",
                          "files: freetrade/CD-Statement-2024-02.pdf")
        self.assertProblem(two, "no 'store_prefix'")
        df = self.load(two.replace("store: out/store", "store: out/store\nstore_prefix: FAM"))
        self.assertEqual(df.store_prefix, "FAM")
        # same account name for different people is fine
        self.assertEqual({a.person for a in df.accounts}, {"AB", "CD"})

    # ---- strictness ----------------------------------------------------
    def test_unknown_keys_named(self):
        self.assertProblem(GOOD.replace("opened:", "openned:"), "unknown key 'openned'")
        self.assertProblem(GOOD + "extra: 1\n", "unknown key 'extra'")

    def test_unknown_type_named(self):
        self.assertProblem(GOOD.replace("freetrade-statement", "freetrade"),
                           "unknown type 'freetrade'")

    def test_missing_required_keys(self):
        self.assertProblem(GOOD.replace("store: out/store\n", ""), "missing required key 'store'")

    def test_unknown_account_type(self):
        self.assertProblem(GOOD.replace("account_type: GIA", "account_type: LISA"),
                           "unknown account_type 'LISA'")

    def test_empty_glob_is_an_error(self):
        self.assertProblem(GOOD.replace("investengine/*.csv", "investengine/*.xlsx"),
                           "no files match 'investengine/*.xlsx'")

    def test_directories_do_not_count_as_matches(self):
        (self.root / "investengine/sub.csv").mkdir()
        df = self.load()
        self.assertEqual([f.name for f in df.accounts[2].sources[0].files], ["cash.csv"])

    def test_file_matched_twice_is_an_error(self):
        text = GOOD.replace("trading-212/Activity-Statement-*.pdf", "freetrade/GIA-Statement-*.pdf")
        self.assertProblem(text, "would be ingested twice")

    def test_duplicate_account_name_for_one_person(self):
        self.assertProblem(GOOD.replace("Trading 212 ISA", "Freetrade GIA"),
                           "duplicate account name")

    def test_opened_after_closed(self):
        self.assertProblem(GOOD.replace("opened: 2023-06-01", "opened: 2023-06-01\n        closed: 2022-01-01"),
                           "is after closed")

    def test_bad_date(self):
        self.assertProblem(GOOD.replace("2023-06-01", "June 2023"), "'opened' must be a date")

    def test_duplicate_yaml_key_is_an_error(self):
        self.assertProblem(GOOD.replace("store: out/store", "store: a\nstore: b"), "duplicate key")

    def test_yaml_boolean_person_key_gets_a_hint(self):
        self.assertProblem(GOOD.replace("  AB:", "  'NO':", 1).replace("'NO':", "NO:"),
                           "put the key in quotes")

    def test_person_and_prefix_formats(self):
        self.assertProblem(GOOD.replace("  AB:", "  ABCDEFGHIJK:"), "short initials")
        self.assertProblem(GOOD.replace("store: out/store", "store: out/store\nstore_prefix: 'a b'"),
                           "store_prefix")

    def test_people_differing_only_by_case_collide(self):
        two = GOOD + "  ab:\n    accounts: []\n"
        self.assertProblem(two, "same person as 'AB'")

    def test_lowercase_person_gives_uppercase_default_prefix(self):
        self.assertEqual(self.load(GOOD.replace("  AB:", "  ab:")).store_prefix, "AB")

    def test_numeric_account_ref_gets_a_hint(self):
        self.assertProblem(GOOD.replace("ACC-123", "00123"), "put it in quotes")

    def test_broken_yaml_and_missing_file(self):
        self.assertProblem("people: [unclosed", "not valid YAML")
        with self.assertRaises(DataFileError):
            load_data_file(self.root / "nope.yaml", TYPES)

    def test_all_problems_reported_together(self):
        text = (GOOD.replace("freetrade-statement", "freetrade")
                    .replace("investengine/*.csv", "investengine/*.xlsx")
                    .replace("account_type: GIA", "account_type: LISA"))
        self.assertGreaterEqual(len(self.problems(text)), 3)

    def test_messages_do_not_leak_file_contents(self):
        (self.root / "freetrade/GIA-Statement-2024-01.pdf").write_text("SECRET-12345")
        for p in self.problems(GOOD.replace("freetrade-statement", "freetrade")):
            self.assertNotIn("SECRET", p)

    def with_scheme(self, value):
        """GOOD, with scheme_name added to the first account (Freetrade GIA)."""
        return GOOD.replace("        account_ref: ACC-123\n",
                            f"        account_ref: ACC-123\n        scheme_name: {value}\n")

    def test_scheme_name_is_optional_and_defaults_to_none(self):
        df = self.load()
        self.assertEqual([a.scheme_name for a in df.accounts], [None, None, None])

    def test_scheme_name_is_carried_on_the_account_and_stripped(self):
        df = self.load(self.with_scheme('"  Example Scheme  "'))
        self.assertEqual(df.accounts[0].scheme_name, "Example Scheme")
        self.assertIsNone(df.accounts[1].scheme_name)

    def test_scheme_name_that_is_not_text_is_rejected(self):
        for bad in ("123", "yes", '""'):
            with self.subTest(bad):
                found = self.problems(self.with_scheme(bad))
                self.assertTrue(any("'scheme_name' must be non-empty text" in p for p in found), found)

    def test_a_blank_scheme_name_is_treated_as_absent(self):
        df = self.load(self.with_scheme(""))          # YAML null, like a blank account_ref
        self.assertIsNone(df.accounts[0].scheme_name)
        
if __name__ == "__main__":
    unittest.main()
