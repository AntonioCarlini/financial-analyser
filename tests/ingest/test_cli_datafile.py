"""CLI tests for --data-file mode (and a directory-mode smoke test).

These test the orchestration only: planning, constraints, one save, one summary.
A toy adapter stands in for the real ones and a fake store records what it is
given, so no fixtures or store schema are involved. Real parsing and the real
store are covered by test_parsers.py, test_store.py and test_cli.py.
"""

import contextlib
import dataclasses
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from statement_ingester import __main__ as cli
from statement_ingester.discovery import CsvFileDiscoverer, SourceFile
from statement_ingester.models import ParsedAccount, ParsedDocument, Transaction
from statement_ingester.providers import DOCUMENT_TYPES, PROVIDERS

LIST_FIELDS = {"positions", "totals", "transactions", "warnings", "notes", "accounts"}


def build(cls, **kw):
    """Make a model object, filling any required field the test does not care about."""
    values = dict(kw)
    for f in dataclasses.fields(cls):
        if (f.name in values or f.default is not dataclasses.MISSING
                or f.default_factory is not dataclasses.MISSING):
            continue
        values[f.name] = [] if f.name in LIST_FIELDS else None
    return cls(**values)


class ToyParser:
    """Reads key=value lines: ref=, accounts= (how many), tx= (comma-separated dates)."""
    name = "toy"
    version = "1"
    coverage = "ranges"
    needs_account_type = True
    discoverer = CsvFileDiscoverer()
    reads = []

    def read(self, path):
        ToyParser.reads.append(Path(path).name)
        kv = dict(line.split("=", 1) for line in Path(path).read_text().splitlines() if "=" in line)
        stamps = [s for s in kv.get("tx", "").split(",") if s]
        accounts = [
            build(ParsedAccount, account_type=None, account_ref=kv.get("ref"), label=None,
                  as_of="2024-03-31", currency="GBP",
                  transactions=[build(Transaction, timestamp=s + "T00:00:00Z", kind="deposit",
                                      amount=1) for s in stamps])
            for _ in range(int(kv.get("accounts", "1")))
        ]
        return build(ParsedDocument, source_type="toy_report", accounts=accounts, warnings=[])

    def parse_text(self, text):
        raise NotImplementedError


class FakeStore:
    instances = []

    def __init__(self, directory, prefix):
        self.directory, self.prefix = directory, prefix
        self.dirty, self.saved, self.calls = False, 0, []
        self.snapshots, self.totals = {}, {}
        FakeStore.instances.append(self)

    def add_account(self, ctx, acct, prov, allow_update):
        self.calls.append((ctx, acct, prov, allow_update))
        self.dirty = True
        return "ADDED", {"transactions": len(acct.transactions)}, []

    def save(self):
        self.saved += 1


YAML = """\
store: store
people:
  AB:
    accounts:
      - name: Toy ISA
        account_type: ISA
        account_ref: ACC-1
{window}        sources:
          - type: toy-report
            files: toy/*.csv
      - name: Toy GIA
        account_type: GIA
        sources:
          - type: toy-report
            files: other/*.csv
"""


class CliDataFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        FakeStore.instances.clear()
        ToyParser.reads.clear()
        for patcher in (
            mock.patch.dict(PROVIDERS, {"toy": ToyParser}),
            mock.patch.dict(DOCUMENT_TYPES, {"toy-report": ToyParser}),
            mock.patch.object(cli, "Store", FakeStore),
            mock.patch.object(cli, "find_gaps", lambda rows: {}),
            mock.patch.object(cli, "find_range_gaps", lambda rows: {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.write("toy/a.csv", "ref=ACC-1\ntx=2024-01-05,2024-02-10")
        self.write("other/b.csv", "ref=ACC-2")

    def write(self, rel, text=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def datafile(self, window=""):
        return self.write("ingest.yaml", YAML.format(window=window))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main([str(a) for a in argv])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    # ---- happy path ----------------------------------------------------
    def test_two_accounts_one_store_one_save_one_summary(self):
        code, out, _ = self.run_cli("--data-file", self.datafile())
        self.assertEqual(code, 0, out)
        self.assertEqual(len(FakeStore.instances), 1)
        store = FakeStore.instances[0]
        self.assertEqual(store.saved, 1)
        self.assertEqual(store.prefix, "AB")
        self.assertEqual(store.directory, (self.root / "store").resolve())
        self.assertEqual(out.count("Summary:"), 1)
        self.assertIn("added 2", out)
        self.assertIn("== AB / Toy ISA (toy-report)", out)

    def test_data_file_constraints_reach_the_store(self):
        self.run_cli("--data-file", self.datafile())
        by_label = {c[0]["account_label"]: c[0] for c in FakeStore.instances[0].calls}
        self.assertEqual(by_label["Toy ISA"]["account_type"], "ISA")
        self.assertEqual(by_label["Toy ISA"]["account_ref"], "ACC-1")
        self.assertEqual(by_label["Toy GIA"]["account_type"], "GIA")
        self.assertEqual(by_label["Toy GIA"]["person"], "AB")

    def test_ref_missing_from_the_file_comes_from_the_data_file(self):
        self.write("toy/a.csv", "tx=2024-01-05")        # no ref= line
        code, out, _ = self.run_cli("--data-file", self.datafile())
        self.assertEqual(code, 0, out)
        refs = {c[0]["account_label"]: c[0]["account_ref"] for c in FakeStore.instances[0].calls}
        self.assertEqual(refs["Toy ISA"], "ACC-1")

    # ---- constraints and rejections -------------------------------------
    def test_ref_mismatch_is_rejected_with_data_file_wording(self):
        self.write("toy/a.csv", "ref=SOMETHING-ELSE")
        code, out, _ = self.run_cli("--data-file", self.datafile())
        self.assertEqual(code, 2)
        self.assertIn("differs from account_ref in the data file", out)
        self.assertNotIn("--account-ref", out)

    def test_two_accounts_in_one_file_is_rejected(self):
        self.write("toy/a.csv", "ref=ACC-1\naccounts=2")
        code, out, _ = self.run_cli("--data-file", self.datafile())
        self.assertEqual(code, 2)
        self.assertIn("must hold exactly one", out)
        self.assertEqual([c[0]["account_label"] for c in FakeStore.instances[0].calls], ["Toy GIA"])

    def test_portfolios_of_one_account_are_allowed(self):
        self.write("toy/a.csv", "ref=ACC-1\naccounts=2")
        with mock.patch.object(ToyParser, "portfolios_per_account", True, create=True):
            code, out, _ = self.run_cli("--data-file", self.datafile())
        self.assertEqual(code, 0, out)
        labels = [c[0]["account_label"] for c in FakeStore.instances[0].calls]
        self.assertEqual(labels.count("Toy ISA"), 2)
        self.assertEqual(labels.count("Toy GIA"), 1)

    def test_window_warning_is_soft(self):
        code, out, _ = self.run_cli(
            "--data-file", self.datafile(window="        opened: 2024-02-01\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("check: account ACC-1: 1 transaction(s) dated before 2024-02-01: 2024-01-05 deposit", out)
        self.assertIn("1 check warning(s)", out)
        self.assertEqual(FakeStore.instances[0].saved, 1)      # still stored

    # ---- planning happens before any parsing ------------------------------
    def test_file_names_are_never_interpreted(self):
        self.write("toy/Whatever name (1).txt", "ref=ACC-1")     # no pattern would accept this
        text = self.datafile().read_text().replace("toy/*.csv", "toy/*")
        self.write("ingest.yaml", text)
        code, out, _ = self.run_cli("--data-file", self.root / "ingest.yaml")
        self.assertEqual(code, 0, out)
        self.assertIn("Whatever name (1).txt", ToyParser.reads)
        self.assertNotIn("IGNORED", out)

    def test_unreadable_file_is_rejected_not_skipped(self):
        text = self.datafile().read_text().replace("toy/*.csv", "toy/*")
        self.write("ingest.yaml", text)
        with mock.patch.object(ToyParser, "read", side_effect=ValueError("not a statement")):
            code, out, _ = self.run_cli("--data-file", self.root / "ingest.yaml")
        self.assertEqual(code, 2)
        self.assertIn("could not read", out)

    def test_bad_data_file_exits_1_without_touching_the_store(self):
        self.write("ingest.yaml", "store: s\npeople:\n  AB:\n    accounts:\n"
                   "      - {name: X, account_type: ISA, sources: [{type: nope, files: 'toy/*.csv'}]}\n")
        code, _, err = self.run_cli("--data-file", self.root / "ingest.yaml")
        self.assertEqual(code, 1)
        self.assertIn("unknown type 'nope'", err)
        self.assertEqual(FakeStore.instances, [])

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_cli("--data-file", self.datafile(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(FakeStore.instances[0].saved, 0)
        self.assertIn("Dry run", out)

    def test_data_file_cannot_be_combined_with_directory_options(self):
        code, _, err = self.run_cli("--data-file", self.datafile(), "--person", "AB")
        self.assertEqual(code, 2)
        self.assertIn("--person", err)

    # ---- directory mode still works ---------------------------------------
    def test_directory_mode_smoke(self):
        code, out, _ = self.run_cli(self.root / "toy", "--store", self.root / "s",
                                    "--person", "ab", "--provider", "toy", "--account-type", "isa")
        self.assertEqual(code, 0, out)
        self.assertIn("ADDED     a.csv  [ISA]", out)
        self.assertEqual(FakeStore.instances[0].prefix, "AB")
        self.assertEqual(FakeStore.instances[0].saved, 1)

    def test_directory_mode_still_requires_its_options(self):
        code, _, err = self.run_cli(self.root / "toy")
        self.assertEqual(code, 2)
        self.assertIn("--store", err)

class SchemeCheckInPrepare(unittest.TestCase):
    """prepare() compares the scheme a document names with scheme_name from the data file."""

    def problems(self, document_scheme, scheme_override):
        acct = build(ParsedAccount, account_type="PENSION", account_ref="R1",
                     as_of="2024-03-31", currency="GBP", scheme=document_scheme)
        sf = SourceFile(Path("x.csv"), "toy_report")
        _ref, _label, problems = cli.prepare(
            sf, acct, ToyParser(), "AB", "Label", None, None,
            cli.DATA_FILE_HINTS, scheme_override)
        return problems

    def test_no_scheme_name_means_no_check(self):
        self.assertEqual(self.problems("Some Scheme", None), [])
        self.assertEqual(self.problems(None, None), [])

    def test_match_ignores_case_and_spacing(self):
        self.assertEqual(self.problems("Example  Group Pension Scheme", "example group PENSION scheme"), [])

    def test_mismatch_rejects_without_quoting_either_name(self):
        found = self.problems("Document Scheme", "Data File Scheme")
        self.assertEqual(len(found), 1)
        self.assertIn("scheme name in the statement differs from scheme_name", found[0])
        for name in ("Document Scheme", "Data File Scheme"):
            self.assertNotIn(name, found[0])

    def test_scheme_name_for_a_document_that_names_no_scheme_is_rejected(self):
        found = self.problems(None, "Data File Scheme")
        self.assertEqual(len(found), 1)
        self.assertIn("does not name a scheme", found[0])
        self.assertNotIn("Data File Scheme", found[0])
        
if __name__ == "__main__":
    unittest.main()
