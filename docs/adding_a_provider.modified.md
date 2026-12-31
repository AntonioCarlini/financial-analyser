# Adding a provider to the statement ingester

How to teach `statement_ingester` to read statements from a new provider (a broker, an
ISA or SIPP platform, a pension scheme). Read it top to bottom the first time; after that
the [checklist](#checklist) is enough.

Back to [README.statement_ingester.md](../README.statement_ingester.md).

## The idea in one paragraph

A provider **adapter** does one job: turn one provider's document into the common model
(`ParsedDocument` holding one or more `ParsedAccount`s). Everything else is shared and you do
not touch it: merging into the CSV store, date ordering, de-duplication, conflict handling,
gap reports, the command line and the tests that apply to every provider. So adding a provider
means writing one adapter file, registering it, and writing test fixtures. Four existing
adapters are worked examples of different shapes:

| Adapter | Input | Shape |
|---|---|---|
| `freetrade` | PDF, one per month | State only: one account, month-end positions and cash. |
| `trading212` | PDF, any date range | State, flows and events: several accounts per file, closing positions, overview totals, trades and dividends. |
| `investengine` | CSV, any date range | One section per portfolio: cash balance, opening balance, transactions. Account type not stated in the file. |
| `scottishwidows` | PDF, one per transaction day | Events only: buy and sell transactions on a pension account. No snapshot and no gap report. Strict parsing; a note can run over several pages and can be empty. |

## Ground rules

These are why the existing adapters look the way they do.

1. **Never lose data silently.** A line that looks like a data row but does not parse must
   produce a rejection, not be skipped. Guard every table: if a line contains an ISIN, or
   starts with a timestamp, or looks like a section title, and your row pattern did not match
   it, that is an error. (A byte-order mark once made an adapter drop a whole portfolio
   without a word; the layout test caught it.)
2. **Unknown vocabulary is rejected by name.** If a transaction type or activity is not in
   your mapping, reject it and say what it was. Do not guess a kind. The mapping then grows
   from real data, one reviewed entry at a time.
3. **Store what the document says. Derive later.** Reported totals are stored as printed.
   Consistency checks are code, not stored columns, so a failed check never loses the original.
4. **Hard problems reject, soft ones warn.** A hard problem (`warnings`) means the account is
   not stored. A soft problem (`notes`) is printed as a `check:` line and the data is still
   stored. Use soft for checks that rest on an assumption you have not yet confirmed on real
   data; promote them to hard once they have proved reliable.
5. **Messages never contain real figures.** Quote rows through `masked()` (letters to `X`,
   digits to `9`). The only exception is vocabulary you need to see to fix the problem, such
   as an unrecognised activity name, and then mask the digits at least.
6. **Do not store personal details.** Names, addresses and customer IDs appear on statements;
   adapters read past them.
7. **`parse_text` is a pure function.** Text in, `ParsedDocument` out: no files, no clock, no
   network. That is what makes it testable without real documents.

## Step 1: study real samples without exposing them

Before pasting samples into a bug report, mask them first.

- **PDFs:** `python inspect_pdf.py FILE.pdf --mask --tables --pages 3 --lines 150` prints the
  text layer with letters replaced by `X` and digits by `9`, plus any tables pdfplumber finds.
- **CSVs:** show the header line as it is and mask the rest:
  ```
  head -1 report.csv
  tail -n +2 report.csv | head -8 | sed -E 's/[A-Za-z]/X/g; s/[0-9]/9/g'
  ```

Then unmask by hand only the fixed vocabulary: section titles, column headings, and the words
that describe a row type. Leave amounts, dates and names masked. Look at two or three
documents from different periods, because layouts change.

Write down the answers to these before you write any code:

- Is there a real text layer? Do tables extract cleanly, or only the text lines? (For PDFs
  here the text lines have always been more reliable than `extract_tables`.)
- What identifies the account: a reference, a name, nothing? Does it say GIA, ISA or pension?
- What date does the document describe: one date, a month, a free range?
- Row formats: separators, thousands commas, negative signs (`-£9.99`), whole numbers with no
  decimals, prices with many decimals, a currency prefix such as `p` for pence.
- Header and footer text that repeats on every page, page counters like `1/8`, wrapped lines.
- Whether one file can hold several accounts, and whether one account can span several pages
  or have a covering letter in front of it.
- Which numbers are reported (totals, balances) and so can be cross-checked.

## Step 2: decide the mapping

Decide these on paper first. Changing them later means regenerating stores.

**What kind of data is it?** Statement content falls into three kinds:

| Kind | Table(s) | Use when the document gives... |
|---|---|---|
| State | `snapshots`, `positions` | Totals or holdings at one moment. |
| Flows | `period_totals` | One figure per measure over a date range (deposits, fees, opening balance). |
| Events | `transactions` | Individual dated items. |

A document can give more than one kind. Fill in only what the document actually states.

A document may give only events (a contract note). Leave `as_of` as `None`: no snapshot is
stored, and `coverage` is `"events"`. A valid document with nothing to store (a note with no
transactions) is accepted and reported as `EMPTY`; it never reaches the store. The rule is
generic: no transactions, positions, totals or snapshot. `ParsedAccount.scheme` is optional: for
documents that name a pension scheme, the data file's `scheme_name` is compared with it,
ignoring case and spacing, and a mismatch rejects the file. It is checked, never stored, and
the messages do not quote either name (a scheme name often identifies an employer).

**Identity.** Each account is `(provider, person, account_ref)`.

- `account_ref` comes from the document. If some documents omit it, the user supplies
  `--account-ref` (or `account_ref` in the data file); the command line already enforces that
  the two agree.
- `account_type` must be `GIA`, `ISA` or `PENSION` (map provider terms; a SIPP is `PENSION`).
  If the document does not say, leave it `None`, set `needs_account_type = True` on the
  adapter, and the user supplies `--account-type` (or `account_type` in the data file).
- `label` is the provider's own name for the account or portfolio, if it has one.
- `person` is never in the document: it comes from `--person` (or the data file).

**Dates.** Pick `source_type` (a short name for the kind of document, for example
`statement`, `activity_statement`, `cash_statement`, `contract_note`). Then:

- `as_of`: an ISO date (`2026-01-31`) or a UTC timestamp (`2026-04-05T20:59:00Z`) for when
  the state applies. `None` if the document gives no state.
- `period_start` / `period_end`: UTC timestamps for the range a flows or events document
  covers. If the document only gives dates, store whole days (`T00:00:00Z` to `T23:59:59Z`).
- Transaction `timestamp`: UTC. Where the document gives a local time, convert it with
  `zoneinfo.ZoneInfo("Europe/London")` and put a summer and a winter case in the fixtures.
- State the time zone you assumed in the adapter's docstring.

**Transactions.** Map the provider's wording onto the kinds below and keep the original in
`raw_type`.

| Kind | Meaning | Notes |
|---|---|---|
| `deposit` / `withdrawal` | Money entering or leaving your holdings from outside | |
| `free_shares` | Shares given to you | |
| `dividend`, `interest`, `fee` | Income and charges | |
| `buy` / `sell` | Trades | `quantity` signed: a sell is negative |
| `corporate_action` | Splits and the like | No cash; signed quantity |
| `transfer` | Cash moving between your own portfolios at the same provider | Other portfolio in `counterparty`; leave out of deposit/withdrawal totals |

Conventions: `amount` is in the account currency and signed from the account's point of view
(money in is positive); `value` and `amount` are never in pence; a native price keeps its own
code in `price_currency` (`GBX` for pence); `fx_rate` is stored as printed and its direction
documented. If you cannot tell whether a price is in pounds or pence, settle it from the
arithmetic (quantity times price against the amount paid), never by assumption.

**Which checks are hard and which soft?** List the arithmetic the document allows (running
balance, parts adding up to a total, quantity times price) and decide each one.

## Step 3: write the adapter

Create `statement_ingester/providers/<name>.py`. An adapter is a class with these members:

| Member | Meaning |
|---|---|
| `name` | The provider key, used by `--provider` and stored in every row, so never rename it. Lower case, matches the fixtures folder. |
| `version` | A string. Bump it whenever the parsing logic changes; it is recorded in every stored row. |
| `coverage` | `"monthly"` (one statement per month: the gap report lists missing months), `"ranges"` (date ranges: it lists uncovered stretches) or `"events"` (individual dated documents such as contract notes: a missing one cannot be told from a day with no activity, so there is no gap report). |
| `needs_account_type` | Optional, default false. True if the documents do not say GIA/ISA/PENSION. |
| `portfolios_per_account` | Optional, default false. True if one file holds several portfolios of one account (InvestEngine). Otherwise a data-file source must hold exactly one account. |
| `discoverer` | How to find the files in a directory. See Step 4. |
| `read(path)` | Extract the text from the file, then call `parse_text`. |
| `parse_text(text)` | The pure function that returns a `ParsedDocument`. |
| `extract_text(path)` | By convention a separate method; the tests replace it with a plain file read. |

What to fill in on each `ParsedAccount`:

| Field | Meaning |
|---|---|
| `account_type`, `account_ref`, `label` | As in Step 2. |
| `scheme` | Optional: the pension scheme name the document prints. Compared with the data file's `scheme_name`; never stored. |
| `as_of`, `currency` | The state date (`None` for an events-only document) and the account currency (ISO code). |
| `portfolio`, `holdings`, `cash` | Totals **as printed**; leave `None` what the document does not state. |
| `period_start`, `period_end` | The range, for flows and events. |
| `positions` | `Position`s: name, ticker, ISIN, quantity, value (account currency), price, FX rate. |
| `totals` | `PeriodTotal`s: one measure each, with names like `deposits` or `opening_balance`. |
| `transactions` | `Transaction`s as in Step 2. |
| `warnings` | Hard problems: the account is rejected. |
| `notes` | Soft problems: printed, data still stored. |

`ParsedDocument.warnings` is for a problem with the whole file (it is rejected as a whole).
Put a problem in an account's `warnings` when it only affects that account, so one bad
portfolio does not block the others.

Here is a complete small adapter for an imaginary provider, "ToyBank", whose monthly CSV looks
like this:

```
Account: TB-1001
Period: 2026-01
Date,Description,Amount,Balance
2026-01-05,Salary,1000.00,1000.00
2026-01-09,Rent,-400.00,600.00
2026-01-20,"Refund, shop",25.50,625.50
```

```python
"""Adapter for the (imaginary) ToyBank monthly CSV statement.

    Account: TB-1001
    Period: 2026-01
    Date,Description,Amount,Balance
    2026-01-05,Salary,1000.00,1000.00
    2026-01-09,Rent,-400.00,600.00

One account per file. The statement does not say what kind of account it is, so the
caller supplies --account-type. Positive amounts are money in, negative money out.
"""
from __future__ import annotations

import csv
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..discovery import CsvFileDiscoverer
from ..models import (ParsedAccount, ParsedDocument, ParseProblem, Transaction,
                      masked, month_end)

ACCOUNT_RE = re.compile(r"^Account:\s*(\S+)$", re.I)
PERIOD_RE = re.compile(r"^Period:\s*(\d{4})-(\d{2})$", re.I)
HEADINGS = ["date", "description", "amount", "balance"]


def money(text: str) -> Decimal:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        raise ParseProblem(f"unrecognised amount {masked(text)!r}")     # never quote real figures


class ToyBankParser:
    name = "toybank"
    version = "1"                     # bump whenever the parsing logic changes
    coverage = "monthly"              # "monthly", "ranges" or "events": selects the gap report
    needs_account_type = True         # the statement does not say GIA/ISA/PENSION
    discoverer = CsvFileDiscoverer()

    def read(self, path: Path) -> ParsedDocument:
        return self.parse_text(self.extract_text(path))

    @staticmethod
    def extract_text(path: Path) -> str:
        return Path(path).read_text(encoding="utf-8-sig")

    @staticmethod
    def parse_text(text: str) -> ParsedDocument:      # pure: no files, no clock, no network
        doc = ParsedDocument(source_type="toybank_statement")
        a = ParsedAccount(currency="GBP")
        doc.accounts.append(a)

        previous_balance = None
        for line in (ln.strip() for ln in text.replace("\ufeff", "").splitlines()):
            if not line:
                continue
            if m := ACCOUNT_RE.match(line):
                a.account_ref = m[1]
            elif m := PERIOD_RE.match(line):
                a.as_of = month_end(int(m[1]), int(m[2])).isoformat()
            elif [c.strip().lower() for c in next(csv.reader([line]))] == HEADINGS:
                continue
            else:
                try:   # every other line must be a transaction row: never skip one silently
                    date_s, description, amount_s, balance_s = [c.strip() for c in next(csv.reader([line]))]
                    amount, balance = money(amount_s), money(balance_s)
                    day = datetime.strptime(date_s, "%Y-%m-%d").date()
                except (ValueError, ParseProblem) as e:
                    a.warnings.append(f"unreadable row: {masked(line)} ({e})")      # hard: rejects the account
                    continue
                if previous_balance is not None and previous_balance + amount != balance:
                    a.warnings.append(f"running balance does not match on {day}")   # hard
                previous_balance = balance
                a.transactions.append(Transaction(
                    timestamp=f"{day}T00:00:00Z",
                    kind="deposit" if amount > 0 else "withdrawal",
                    raw_type=description,                                           # the provider's own wording
                    amount=amount, currency="GBP"))

        a.cash = previous_balance
        if a.account_ref is None:
            a.warnings.append("no 'Account:' line found")
        if a.as_of is None:
            a.warnings.append("no 'Period:' line found")
        if a.cash is None:
            a.warnings.append("no transaction rows found")
        if any(abs(t.amount) > 100000 for t in a.transactions):
            a.notes.append("an unusually large amount: check it")                   # soft: stored, but flagged
        return doc
```

Things to notice in it:

- Every line that is not a heading or a known field must be a transaction row; if it does not
  parse, it becomes a hard warning with the row masked.
- `warnings` for what is wrong, `notes` for what is only suspicious.
- The first row's balance cannot be verified without an opening balance, so the running-balance
  check starts at the second row.
- It never raises for bad input. Raise `ParseProblem` only internally and convert it.

## Step 4: make the files discoverable

A discoverer is a `Discoverer` subclass (in `discovery.py`). Implement `classify(path)`, which
judges one file by its name and returns `(SourceFile, None)` or `(None, reason)`, and
optionally `sort_key(sf)` if the order matters. `discover(directory)` is built on `classify`,
so the two always agree. Directory mode uses it; data-file mode names its files explicitly and
never interprets file names, so there `classify` is not consulted. Provided:

| Discoverer | Finds |
|---|---|
| `MonthlyFilenameDiscoverer` | `<TYPE>-Statement-YYYY-MM.pdf`; the type and month are hints that are cross-checked against the contents |
| `ActivityStatementDiscoverer` | `Activity-Statement*.pdf`; dates come from inside the file |
| `CsvFileDiscoverer` | any `.csv`; the adapter decides from the contents whether it understands it |
| `ContractNoteDiscoverer` | `YYYY-MM-DD-Contract-Note[-N].pdf`; the date is not used as a hint |

If none fits, add a subclass. Hints on a `SourceFile` (`account_type`, `year`, `month`) are
optional; when you give them, directory mode rejects a document whose contents disagree. The
year and month are compared with `as_of`, so a provider with no snapshot (events only) gets no
filename cross-check.

## Step 5: register it

In `statement_ingester/providers/__init__.py`, import the class and add it to both registries:

- `PROVIDERS`, keyed by the provider name. `--provider` accepts it, and it is stored in every
  row, so never rename it.
- `DOCUMENT_TYPES`, keyed by `<provider>-<document>` in kebab-case (for example
  `scottishwidows-contract-note`). This is the `type:` in the data file, and one provider can
  have several. Document-type names are user-facing, but renaming one breaks every data file
  that uses it.

`test_registry.py` checks that the two agree and that the naming holds, and the shared tests
start applying to the new provider.

## Step 6: fixtures and tests

Create `tests/ingest/fixtures/<name>/` (the folder name must equal `name`). A fixture is a
plain text file that looks like the text your adapter receives; for a PDF provider that is the
output of `extract_text`, for a CSV provider the file itself. **Fixtures are synthetic:** build
them from your masked samples with invented values, never from a real statement. Make the
arithmetic in the clean ones consistent, so the totals really do add up. For a multi-page PDF,
mark the page boundaries the way your `extract_text` does (the Scottish Widows adapter joins
pages with a `--- page break ---` line).

Name them by what you expect (the tests enforce this):

| Name | Must... |
|---|---|
| `anything.txt` | be accepted with no warnings and no notes |
| `bad_*.txt` | be rejected: at least one hard problem |
| `notes_*.txt` | be accepted but raise at least one soft note |
| `limitation_*.txt` | document a known gap: it parses without complaint but not correctly |

You need at least one clean fixture. Beyond that, cover:

- a typical statement; one with nothing in it (no holdings, no transactions);
- every layout quirk you have seen in real documents (a missing account reference, a table
  that continues on a second page, a wrapped name, a negative number, pence, a covering
  letter);
- one `bad_` fixture for each hard check, and one `notes_` fixture for each soft check (a
  fixture that produces any soft note, such as "other pages ignored", must be named `notes_*`);
- every kind of transaction you map. **A mapping with no fixture is a mapping with no test.**

Here is the ToyBank failing case, a running balance that does not add up:

```
Account: TB-1001
Period: 2026-01
Date,Description,Amount,Balance
2026-01-05,Salary,1000.00,1000.00
2026-01-09,Rent,-400.00,650.00
```

Generate the expected output, then **read it**:

```
INGEST_UPDATE_GOLDEN=1 python -m unittest tests.ingest.test_parsers
git diff tests/ingest/fixtures/<name>/
```

Each `.expected.json` is the canonical form of what your adapter produced. Generating it blesses
whatever the adapter currently does, so check by eye: signs, counts, that totals add up, that
dates and times are right, that nothing is missing. Then run the whole suite:

```
python -m unittest discover -s tests/ingest -t .
```

With only the adapter, the fixtures and the registration, the shared tests now check that:

- the output matches the expected file (`GoldenTests`);
- accepted documents are well formed: account type and reference present, `as_of` and
  currencies valid (`as_of` is `None` for an `"events"` adapter), transaction kinds known,
  buys and sells signed correctly;
- parsing is repeatable and does not depend on indentation or blank lines;
- the fixture names mean what they say;
- ingesting your provider leaves every other provider's stored rows untouched, in either order.

Then add tests for behaviour specific to your provider. Pick the file by what you are testing:

- Anything that goes through the real store (statuses, idempotence, a constraint reaching the
  store, rejection without storing anything): follow `test_scottishwidows_cli.py`. It writes a
  data file in a temporary directory, patches `extract_text` to read the dummy file as text, and
  calls the real `main()`.
- Orchestration only (planning, one save, one summary, constraint wording): `test_cli_datafile.py`
  uses a toy adapter and a fake store, so no fixtures or store schema are involved.
- Directory mode: `test_cli.py`.
- Rules that deserve to be stated outright (signs, time zones, each rejection and its masked
  message): a `test_<name>.py` of its own, as `test_scottishwidows.py` does.

**Test your tests.** Temporarily break the adapter (flip a sign, delete a check, change a
kind) and confirm the suite fails. Anything that survives is a missing fixture. When this was
done for the InvestEngine adapter, an unsigned sale quantity survived until a fixture with a
sale was added. Do the same for shared code you touch: removing the `scheme_name` comparison
from `prepare()` must fail three tests.

## Step 7: try it on real statements

Always look before you write. With a data file (the normal way):

```
python -m statement_ingester --data-file ingest.yaml --dry-run
```

Or, for an ad hoc run over one folder:

```
python -m statement_ingester <folder> --provider <name> --store <store> --person AB --dry-run
```

Read every `REJECTED`, `EMPTY` and `check:` line. Because messages are masked they are safe to
share.

**Every real-world failure becomes a fixture first.** Reproduce the layout with synthetic
text, watch the test fail, then fix the adapter, then regenerate and review the expected file.
Bump `version` when parsing logic changes. If stored data would now parse differently the run
reports `CONFLICT`; review the change, then re-run with `--allow-update`.

When it is clean, drop `--dry-run`, then run it a second time: every line should read
`UNCHANGED`. For regression protection against your real documents, add a `<name>/` folder to
your private corpus and bless it as described in `tests/ingest/README.md`; read the blessed
output before trusting it.

## Step 8: document it

In `README.statement_ingester.md`: add the provider to the supported-sources table, add a
paragraph under provider notes (file naming, what it gives, any command-line or data-file
options it needs, the wording understood so far), and add anything unverified to the known
limitations.

## Checklist

- [ ] Studied masked samples from more than one period; listed the questions in Step 1.
- [ ] Decided the mapping on paper: tables, identity, dates, kinds, signs, hard and soft checks.
- [ ] `providers/<name>.py` with `name`, `version`, `coverage` (`monthly`, `ranges` or `events`),
      `discoverer`, `read`, `parse_text` (and `needs_account_type` or `portfolios_per_account`
      if required).
- [ ] No line that looks like data can be skipped silently; unknown vocabulary is rejected by name.
- [ ] Messages mask their figures.
- [ ] Discoverer chosen or added; adapter registered in `PROVIDERS` and `DOCUMENT_TYPES`.
- [ ] Synthetic fixtures: clean, edge cases, a `bad_` per hard check, a `notes_` per soft check,
      every mapped kind covered.
- [ ] Expected output generated and read by eye; the full suite passes.
- [ ] Deliberately broke the adapter and confirmed the tests noticed.
- [ ] Provider-specific tests, including an end-to-end one through the real store.
- [ ] `--dry-run` on real statements; every failure became a fixture before it was fixed; a
      second real run reports everything `UNCHANGED`.
- [ ] README updated; real documents added to the private corpus.

## Pitfalls seen so far

- **Skipping instead of stopping.** Read every line after a section starts rather than
  stopping at the first line that does not match. Tables continue across pages with repeated
  headers and footers between the rows.
- **Page furniture.** Page counters (`1/8`), repeated headers and legal footers must not
  look like rows or break sections.
- **Multi-page documents.** Join pages with a visible marker line, not a form feed: re-flowing
  the text in tests destroys form feeds. Find your document's page by its content, not by
  position. One document can run onto later pages (the "Please note:" text of a long contract
  note moved to page 2), so read on until the document's own ending has been seen. Ignore
  other pages (a covering letter) only after checking that they hold none of your data
  patterns, and report them as a soft note so a change is noticed.
- **Masking artefacts.** `--mask` can print lines that are not in the PDF (a masked copy of a
  nearby sentence once appeared). Compare with the unmasked text before building a rule on a
  line.
- **Table extraction.** `layout=True` text is padded with blank lines; drop them before
  limiting output. `extract_tables` has produced stray columns of digits.
- **Number formats.** `£1,234`, `-£9.99`, whole numbers with no decimals, prices with eight
  decimals, `p` for pence, `15%`.
- **Signs.** Decide once, document it, and put a fixture on each direction.
- **Pounds or pence.** Settle it from the arithmetic and record `GBX` where it applies.
- **Local times.** Convert to UTC with `zoneinfo`, and put a summer and a winter fixture on it.
- **Wrapped names.** The numbers may sit on either line; at least one layout cannot be
  detected. Record what you cannot catch as a `limitation_` fixture.
- **Several accounts in one file.** Split by account so that one account's problem does not
  reject the rest, and make sure a rejected account does not cause false warnings about
  cross-checks (such as transfers) in the others.
- **Valid but empty.** A well-formed document with nothing in it is accepted (and reported as
  `EMPTY`), not rejected: the user wants to know it arrived and was understood.
- **Filenames lie.** Use them as hints and cross-check; take dates from the contents.
- **Time of day and time zone.** Where the source has dates only, stamp 00:00:00 UTC and say so.
  Where it has times, say what zone you assumed.
- **Missing identifiers.** Some documents omit the account reference or type; that is what
  `--account-ref` and `--account-type` (or the data file's `account_ref` and `account_type`)
  are for.

## Reference: how the store treats your output

The store identifies a row by these columns. Your adapter decides some of them, so keep them
stable from one run to the next:

| Table | A row is identified by |
|---|---|
| snapshots | provider, person, account_ref, source_type, as_of |
| positions | belong to a snapshot; replaced with it |
| period_totals | provider, person, account_ref, source_type, period_start, period_end, measure |
| transactions | provider, person, account_ref, source_type, timestamp, kind, ISIN or ticker, instrument_name, counterparty, amount, external_id, and a sequence number |

Consequences for an adapter:

- The same document parsed twice must give identical rows, so the second run reports
  `UNCHANGED`. Do not put anything volatile in a row.
- Overlapping reports de-duplicate transactions automatically if their identifying fields
  are equal. Provide an `external_id` (an order or transaction reference) whenever the
  document has one.
- Two genuinely identical rows in one document are both kept: the store numbers them.
- Totals from overlapping date ranges are all kept; they are not merged.
- A document that yields no snapshot, totals or transactions (`EMPTY`) never reaches the store,
  so it leaves no trace there.
- Provenance (`source_file`, `source_sha256`, `parser_version`) and the free-text label never
  count as changes.

## Reference: when the shared model has to change

Rarely, a provider needs something the model cannot express. It has happened three times: a
`transfer` kind, and `instrument_name` and `counterparty` columns, for InvestEngine; and
`ParsedAccount.scheme`, for Scottish Widows. The recipe:

1. Add the field or kind in `models.py` (and `TRANSACTION_KINDS` for a kind).
2. For a new column, add it to the matching field list in `store.py`; if it is part of what makes
   a row unique, add it to the key function and to the sequence-numbering code beside it. A field
   that is checked but not stored (like `scheme`) needs no change in `store.py`.
3. Regenerate every expected file and check that for the *existing* providers only empty new
   fields were added. A field that the canonical dump includes adds a key to every expected file
   for every provider, so check that nothing else moved:
   ```
   git diff -U0 -- 'tests/ingest/fixtures/*/*.expected.json' \
     | grep '^[+-]' | grep -v '^+++\|^---' | grep -v '"new_field": null'
   ```
   This should print nothing.
4. Update the READMEs.
5. A new column changes the CSV layout, so existing stores are refused with an "unexpected
   columns" message. Delete them and re-ingest; they are regenerated from the statements.

Keep model changes rare and deliberate: every adapter and every stored file depends on them.
