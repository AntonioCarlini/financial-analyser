"""CLI.

One directory, one provider:
    python -m statement_ingester STATEMENTS_DIR --store STORE_DIR --person AB [--provider P]

Everything described by a data file (see docs/examples/ingest.example.yaml):
    python -m statement_ingester --data-file ingest.yaml [--allow-update] [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

from .discovery import SourceFile
from .models import ACCOUNT_TYPES, validate_account
from .providers import DOCUMENT_TYPES, PROVIDERS
from .store import Store, StoreError, find_gaps, find_range_gaps

DEFAULT_PROVIDER = "freetrade"
DIRECTORY_HINTS = ("--account-ref", "--account-type")
DATA_FILE_HINTS = ("account_ref in the data file", "account_type in the data file")


def prepare(sf, acct, parser, person, label_override, ref_override, type_override=None,
            hints=DIRECTORY_HINTS, scheme_override=None):
    """Cross-check hints against contents. Returns (account_ref, label, problems).

    `hints` are the names used in messages for the two overrides (command-line
    options in directory mode, data-file keys in data-file mode).
    """
    ref_hint, type_hint = hints
    problems = list(acct.warnings)
    ref = acct.account_ref or ref_override
    if ref is None:
        problems.append(f"no account reference in the statement; supply one with {ref_hint}")
    elif acct.account_ref and ref_override and acct.account_ref != ref_override:
        problems.append(f"account reference in the statement differs from {ref_hint}: "
                        f"statement has {acct.account_ref!r}, {ref_hint} is {ref_override!r}")
    if acct.account_type is None and type_override is None:
        problems.append(f"the report does not say what kind of account this is; supply {type_hint}")
    elif acct.account_type and type_override and acct.account_type != type_override:
        problems.append(f"account type in the statement differs from {type_hint}")
    elif acct.account_type is None:
        acct.account_type = type_override
    if sf.account_type and acct.account_type and acct.account_type != sf.account_type:
        problems.append(f"filename says {sf.account_type} but statement says {acct.account_type}")
    if sf.year is not None and acct.as_of and acct.as_of[:7] != f"{sf.year}-{sf.month:02d}":
        problems.append(f"filename says {sf.year}-{sf.month:02d} but statement says {acct.as_of[:7]}")
    if scheme_override is not None:
        if acct.scheme is None:
            problems.append("scheme_name is set in the data file, but this kind of document "
                            "does not name a scheme")
        elif " ".join(acct.scheme.split()).casefold() != " ".join(scheme_override.split()).casefold():
            problems.append("scheme name in the statement differs from scheme_name in the data file")
    if not problems:
        problems = validate_account(acct)
    label = label_override or acct.label or f"{parser.name.title()} {acct.account_type}"
    return ref, label, problems


def window_notes(acct, ref, opened, closed, show=5):
    """Soft check: transactions dated outside the account's opened/closed window.

    Names the account/portfolio and lists up to `show` dates with their kinds
    (no amounts, instruments or counterparties), earliest first.
    """
    if not (opened or closed):
        return []
    lo = opened.isoformat() if opened else None
    hi = closed.isoformat() if closed else None
    early, late = [], []
    for t in acct.transactions:
        day = (t.timestamp or "")[:10]
        if not day:
            continue
        if lo and day < lo:
            early.append((day, t.kind))
        elif hi and day > hi:
            late.append((day, t.kind))
    notes = []
    for word, items, bound in (("before", sorted(early), lo), ("after", sorted(late), hi)):
        if items:
            listed = ", ".join(f"{d} {k}" for d, k in items[:show])
            more = f", and {len(items) - show} more" if len(items) > show else ""
            notes.append(f"account {ref}: {len(items)} transaction(s) dated {word} {bound}: "
                         f"{listed}{more}")
    return notes

class Run:
    """Everything one invocation accumulates: one store, one tally, one summary."""

    def __init__(self, store, allow_update):
        self.store = store
        self.allow_update = allow_update
        self.tally = {}
        self.bad = 0
        self.check_warnings = 0

    def ingest(self, sf, parser, person, label_override=None, ref_override=None,
               type_override=None, hints=DIRECTORY_HINTS, single_account=False,
               window=(None, None), scheme_override=None):
        """Read one file and add its account(s) to the store, printing one line per outcome."""
        try:
            doc = parser.read(sf.path)
        except Exception as e:  # unreadable/corrupt file: report and carry on
            print(f"REJECTED  {sf.path.name}\n            could not read: {e}")
            self.bad += 1
            return
        sha = hashlib.sha256(sf.path.read_bytes()).hexdigest()
        prov = {"source_file": sf.path.name, "source_sha256": sha, "parser_version": parser.version}
        if not doc.accounts or doc.warnings:
            print(f"REJECTED  {sf.path.name}")
            for w in doc.warnings:
                print(f"            {w}")
            self.bad += 1
            return
        if (single_account and len(doc.accounts) > 1
                and not getattr(parser, "portfolios_per_account", False)):
            print(f"REJECTED  {sf.path.name}")
            print(f"            contains {len(doc.accounts)} accounts, but a data-file source "
                  "must hold exactly one account")
            self.bad += 1
            return
        for acct in doc.accounts:
            ref, label, problems = prepare(sf, acct, parser, person, label_override,
                                           ref_override, type_override, hints, scheme_override)
            tag = f"{acct.account_type or '?'}"
            if problems:
                print(f"REJECTED  {sf.path.name}  [{tag}]")
                for p in problems:
                    print(f"            {p}")
                self.bad += 1
                continue
            if not (acct.transactions or acct.positions or acct.totals or acct.as_of):
                self.tally["EMPTY"] = self.tally.get("EMPTY", 0) + 1
                print(f"{'EMPTY':<9} {sf.path.name}  [{tag}]  no transactions")
                for n in acct.notes:
                    print(f"            check: {n}")
                    self.check_warnings += 1
                continue

            ctx = {"provider": parser.name, "person": person, "account_ref": ref,
                   "account_type": acct.account_type, "account_label": label,
                   "source_type": doc.source_type}
            status, counts, differing = self.store.add_account(ctx, acct, prov, self.allow_update)
            self.tally[status] = self.tally.get(status, 0) + 1
            added = ", ".join(f"{k} {v}" for k, v in counts.items() if v)
            extra = f" (differs in: {', '.join(differing)})" if differing else ""
            print(f"{status:<9} {sf.path.name}  [{tag}]  {added}{extra}")
            if status == "CONFLICT":
                print("            use --allow-update to replace the stored version")
                self.bad += 1
            for n in list(acct.notes) + window_notes(acct, ref, *window):
                print(f"            check: {n}")
                self.check_warnings += 1

    def finish(self, store_dir, prefix, dry_run, pairs):
        """Save once, print the one summary and the gap reports. Returns the exit status."""
        if self.store.dirty and not dry_run:
            self.store.save()
            print(f"\nWrote {store_dir} ({prefix}_*.csv)")
        elif self.store.dirty:
            print("\nDry run: nothing written")
        print("Summary: "
              + (", ".join(f"{k.lower()} {v}" for k, v in sorted(self.tally.items())) or "nothing to do")
              + (f", {self.bad} problem(s)" if self.bad else "")
              + (f", {self.check_warnings} check warning(s)" if self.check_warnings else ""))
        for parser, person in pairs:
            print_gaps(self.store, parser, person)
        return 2 if self.bad else 0


def print_gaps(store, parser, person):
    if parser.coverage == "events":
        return
    mine = lambda rows: [r for r in rows if r["provider"] == parser.name and r["person"] == person]
    if parser.coverage == "monthly":
        gaps = find_gaps(mine(store.snapshots.values()))
        label = "Missing statements"
    else:
        gaps = find_range_gaps(mine(store.totals.values()))
        label = "Dates not covered by any statement"
    for (prov_, who, ref), items in gaps.items():
        print(f"{label} for {who} {prov_} account {ref}: {', '.join(items)}")


def build_parser():
    ap = argparse.ArgumentParser(prog="python -m statement_ingester", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("statements_dir", type=Path, nargs="?",
                    help="directory containing statement files (not with --data-file)")
    ap.add_argument("--data-file", type=Path,
                    help="YAML describing the store, people, accounts and statement files; "
                         "replaces STATEMENTS_DIR and the options marked [directory mode]")
    ap.add_argument("--store", type=Path,
                    help="[directory mode] directory holding the consolidated CSVs "
                         "(created if missing)")
    ap.add_argument("--person", help="[directory mode] owner's initials, e.g. AB")
    ap.add_argument("--store-prefix", help="[directory mode] file name prefix (default: the "
                    "person's initials). Use one prefix for several people to keep them in the "
                    "same files.")
    ap.add_argument("--provider", choices=sorted(PROVIDERS),
                    help=f"[directory mode] default: {DEFAULT_PROVIDER}")
    ap.add_argument("--account-ref", help="[directory mode] account reference: used when a "
                    "statement doesn't print one, and checked against it when it does "
                    "(single-account runs)")
    ap.add_argument("--account-type", type=str.upper, choices=ACCOUNT_TYPES,
                    help="[directory mode] GIA, ISA or PENSION, for reports that do not say "
                         "(InvestEngine); checked against the report when it does")
    ap.add_argument("--account-label", help="[directory mode] free-text label stored with new rows")
    ap.add_argument("--allow-update", action="store_true",
                    help="overwrite stored data whose parsed content differs")
    ap.add_argument("--dry-run", action="store_true", help="report what would happen; write nothing")
    return ap


def open_store(directory, prefix):
    try:
        return Store(directory, prefix)
    except StoreError as e:
        print(f"Store problem: {e}", file=sys.stderr)
        return None


# --------------------------------------------------------------------------
# Directory mode (unchanged behaviour)
# --------------------------------------------------------------------------

def run_directory(ap, args):
    if args.statements_dir is None or args.store is None or args.person is None:
        ap.error("STATEMENTS_DIR, --store and --person are required (or use --data-file)")
    if not re.fullmatch(r"[A-Za-z0-9]{1,10}", args.person):
        ap.error("--person should be short initials (letters/digits only)")
    person = args.person.upper()
    prefix = args.store_prefix or person
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", prefix):
        ap.error("--store-prefix may only contain letters, digits, '-' and '_'")
    if not args.statements_dir.is_dir():
        print(f"Not a directory: {args.statements_dir}", file=sys.stderr)
        return 1

    parser = PROVIDERS[args.provider or DEFAULT_PROVIDER]()
    store = open_store(args.store, prefix)
    if store is None:
        return 1

    run = Run(store, args.allow_update)
    files, ignored = parser.discoverer.discover(args.statements_dir)
    for sf in files:
        run.ingest(sf, parser, person, args.account_label, args.account_ref, args.account_type)
    for path, reason in ignored:
        print(f"IGNORED   {path.name}: {reason}")
    return run.finish(args.store, prefix, args.dry_run, [(parser, person)])


# --------------------------------------------------------------------------
# Data-file mode
# --------------------------------------------------------------------------

DIRECTORY_ONLY = ("statements_dir", "store", "person", "store_prefix", "provider",
                  "account_ref", "account_type", "account_label")


def run_data_file(ap, args):
    clashes = [("STATEMENTS_DIR" if n == "statements_dir" else "--" + n.replace("_", "-"))
               for n in DIRECTORY_ONLY if getattr(args, n) is not None]
    if clashes:
        ap.error(f"--data-file replaces {', '.join(clashes)}: put that information in the file")

    try:
        from .datafile import DataFileError, load_data_file   # needs pyyaml
    except ModuleNotFoundError as e:
        if e.name != "yaml":
            raise
        print("--data-file needs the pyyaml package: pip install pyyaml", file=sys.stderr)
        return 1
    try:
        df = load_data_file(args.data_file, sorted(DOCUMENT_TYPES))
    except DataFileError as e:
        print(e, file=sys.stderr)
        return 1

    # Every file the data file names is processed as it is: nothing is inferred
    # from the file name (the adapters read dates and accounts from the contents).
    parsers, plan = {}, []
    for acct in df.accounts:
        for src in acct.sources:
            cls = DOCUMENT_TYPES[src.doc_type]
            parser = parsers.setdefault(cls, cls())
            plan.append((acct, src, parser, [SourceFile(path, "explicit") for path in src.files]))
            
    store = open_store(df.store_dir, df.store_prefix)
    if store is None:
        return 1

    run = Run(store, args.allow_update)
    pairs = []
    for acct, src, parser, files in plan:
        person = acct.person.upper()
        if (parser, person) not in pairs:
            pairs.append((parser, person))
        print(f"== {acct.person} / {acct.name} ({src.doc_type})")
        for sf in files:
            run.ingest(sf, parser, person, label_override=acct.name,
                       ref_override=acct.account_ref, type_override=acct.account_type,
                       hints=DATA_FILE_HINTS, single_account=True,
                       window=(acct.opened, acct.closed), scheme_override=acct.scheme_name)
    return run.finish(df.store_dir, df.store_prefix, args.dry_run, pairs)


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.data_file is not None:
        return run_data_file(ap, args)
    return run_directory(ap, args)


if __name__ == "__main__":
    sys.exit(main())
