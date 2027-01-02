# Statement ingester (`statement_ingester`)

Reads statements from investment and pension providers (PDFs and CSVs today) and turns them
into uniform, date-ordered CSV tables. The tables are meant for analysis with other tools:
the performance of an individual GIA, ISA or pension, checking that documents agree
with each other, and a consolidated view across providers and people.

Each provider has its own adapter. Adapters only translate one provider's documents into a
common model. Merging, ordering, de-duplication and checking are shared.

Back to the [main README](README.md).

## Supported sources

| Provider | Document | What it contains | Adapter | Document type (data file) |
|---|---|---|---|---|
| Freetrade | Monthly statement PDF | Month-end positions, cash and totals | `freetrade` | `freetrade-statement` |
| Trading 212 | Activity statement PDF, any date range | Closing positions and cash, overview totals for the range, trades, deposits, free shares, dividends | `trading212` | `trading212-activity-statement` |
| InvestEngine | Cash Statement CSV report, any date range | One section per portfolio: opening and closing cash, deposits, transfers between your portfolios, purchases | `investengine` | `investengine-cash-statement` |
| Scottish Widows | Contract note PDF, one per transaction day | Buy and sell transactions on a Group Personal Pension: fund, ISIN, units, price, charges, amount. Transactions only: no holdings or valuations | `scottishwidows` | `scottishwidows-contract-note` |

Not built yet: Trading 212 annual statements and costs-and-charges reports, the Freetrade
CSV export, InvestEngine's quarterly valuation PDFs (which would give holdings), Scottish
Widows annual benefit statements (which would give holdings and let the contract notes be
checked), and manual entry of a pension's opening position.

## Bank and card downloads

Four converters turn bank and card data into the [standard CSV format](docs/standard_csv_format.md)
that the analyser reads. They run on their own, and use neither the data
file below nor the store:

```
python -m statement_ingester.providers.lloyds export.csv -o standard.csv
python -m statement_ingester.providers.amex amex.csv -o standard.csv
python -m statement_ingester.providers.capitalone PDF_OR_DIR --output-dir OUT
python -m statement_ingester.providers.natwest PDF_OR_DIR --output-dir OUT
```

## Requirements

- Python 3.12 (what it is developed on).
- `pip install pdfplumber`, needed only to read real PDFs. The test suite does not need it.
- `pip install pyyaml`, needed only for `--data-file` mode. Directory mode runs without it.

## Quick start

Run from the repository root. Both ways have a `--dry-run` option.

### With a data file (recommended)

A YAML file says where the statements are and what they are, so that every provider, account
and person is ingested in one run, into one store:

```
python -m statement_ingester --data-file ~/finance/ingest.yaml --dry-run
```

```yaml
store: ../finance-data/store      # directory for the CSV store; relative to this file
store_prefix: FAM                 # optional with one person (default: their key, upper-cased);
                                  # required with several, who share one store
people:
  AB:                             # 1-10 letters or digits; upper-cased; quote NO/ON/Y/N
    accounts:
      - name: Freetrade GIA       # unique per person; stored as the label
        account_type: GIA         # GIA | ISA | PENSION (SIPP accepted); a constraint, not a label
        account_ref: "ACC-123"    # optional; quote it; a fallback and a cross-check
        opened: 2023-06-01        # optional; closed likewise
        sources:
          - type: freetrade-statement                  # a document type from the table above
            files: freetrade/GIA-Statement-*.pdf       # a glob, or a list of globs
      - name: Scottish Widows pension
        account_type: PENSION
        account_ref: "AB1234567"            # the Membership number on the contract notes
        scheme_name: "Example Group Pension Scheme"   # optional: checked against each note
        sources:
          - type: scottishwidows-contract-note
            files: scottishwidows/????-??-??-Contract-Note*.pdf
```

`docs/examples/ingest.example.yaml` is a fake template. Keep your real data file **outside the
repository**, beside the statements: it holds real details.

How the data file behaves:

- Everything is validated up front and every problem is reported together. Unknown keys,
  unknown document types, bad account types, repeated keys and bad dates are rejected by name.
- Paths (`store`, `files`) are relative to the data file, not the working directory. `~` is
  expanded; absolute paths and `**` are allowed.
- A glob that matches nothing is an error. A file matched by two sources is an error, because
  it would be ingested twice.
- `account_type` and `account_ref` are constraints on what is found in each file, as
  `--account-type` and `--account-ref` are: a mismatch rejects that file, and a missing
  reference in the document is filled from the data file. `scheme_name` works the same way for
  documents that name a pension scheme: it is compared ignoring case and spacing, a mismatch
  rejects the file, and neither name is quoted in the message.
- In data-file mode file names are never interpreted: every file named is processed as it is.
  The adapters read dates and accounts from the contents.
- A data-file source must hold exactly one account. A provider whose file holds several
  portfolios of one account (InvestEngine) is the exception: leave `account_ref` blank for it.
- `opened` and `closed` only drive a soft check: transactions dated outside the window are
  reported as a `check:` line.
- One store is opened, saved once (unless `--dry-run`) and summarised once.

### For one directory and one provider

```
python -m statement_ingester ~/statements/freetrade --provider freetrade \
    --store ~/finance-data --person AB --account-ref <your-account-reference> --dry-run

python -m statement_ingester ~/statements/trading212 --provider trading212 \
    --store ~/finance-data --person AB --dry-run

python -m statement_ingester ~/statements/investengine --provider investengine \
    --store ~/finance-data --person AB --account-type ISA --dry-run

python -m statement_ingester ~/statements/scottishwidows --provider scottishwidows \
    --store ~/finance-data --person AB --dry-run
```

Drop `--dry-run` to write. The statements directory is only ever read. The store
directory is created if it does not exist, but only when there is valid data to put in it.

| Option | Meaning |
|---|---|
| `--data-file` | The YAML file above. It replaces `statements_dir` and every option marked "directory mode" below; combining them is an error. |
| `statements_dir` | [directory mode] Directory containing the statements. |
| `--provider` | [directory mode] Which adapter to use (`freetrade`, `investengine`, `scottishwidows`, `trading212`). |
| `--store` | [directory mode] Directory for the output CSVs. Keep it outside the repository. |
| `--person` | [directory mode] The owner's initials, for example `AB`. Stored in every row. |
| `--store-prefix` | [directory mode] File name prefix. Defaults to the person's initials. Use one prefix for several people to keep them in the same files. |
| `--account-ref` | [directory mode] Account reference to use when a statement does not print one, and to check against it when it does. For single-account runs only. |
| `--account-type` | [directory mode] `GIA`, `ISA` or `PENSION`, for reports that do not say which (InvestEngine). Checked against the report when it does say. Applies to every account in the run. |
| `--account-label` | [directory mode] Free-text label stored with new rows. |
| `--allow-update` | Replace stored data whose parsed content has changed. Without it, a change is reported as a conflict and nothing is altered. |
| `--dry-run` | Report what would happen and write nothing. |

The exit status is 0 on success, 2 if any statement was rejected or conflicted, and 1 for
a bad directory, an unreadable store or an unusable data file (in which case nothing is
parsed).

## What you get

Statement content falls into three kinds, so there are four tables per prefix:

| File | Holds | Kind |
|---|---|---|
| `{prefix}_snapshots.csv` | Totals reported for an account at one moment | state |
| `{prefix}_positions.csv` | The holdings belonging to a snapshot | state |
| `{prefix}_period_totals.csv` | One measure over a date range, one row per measure (deposits, dividends, fees, and so on) | flows |
| `{prefix}_transactions.csv` | Individual dated events: trades, deposits, dividends | events |

All providers share the same files and are told apart by the `provider` column. A provider
whose documents are only events (Scottish Widows contract notes) writes only
`{prefix}_transactions.csv`: it has no snapshot.

### Columns

Every table starts with identifying columns: `provider`, `person`, `account_ref`,
`source_type` (the kind of document, for example `statement`, `activity_statement` or
`contract_note`). Snapshot, period-total and transaction rows also end with provenance
columns: `source_file`, `source_sha256`, `parser_version`.

- **snapshots:** `account_type`, `account_label`, `as_of`, `currency`, `portfolio_reported`,
  `holdings_reported`, `cash_reported`.
- **positions:** `as_of`, `instrument_name`, `ticker`, `isin`, `quantity`, `value`, `currency`,
  `price`, `avg_price`, `price_currency`, `fx_rate`.
- **period_totals:** `period_start`, `period_end`, `measure`, `amount`, `currency`.
- **transactions:** `timestamp`, `kind`, `raw_type`, `ticker`, `isin`, `instrument_name`,
  `quantity`, `price`, `price_currency`, `fx_rate`, `amount`, `currency`, `fees`, `fx_fee`,
  `withholding_tax`, `counterparty`, `external_id`, `seq`.

### Conventions

- **Account types:** `GIA`, `ISA` or `PENSION`. Provider terms are mapped onto these (a SIPP
  is `PENSION`). Where a report does not say, supply `--account-type` (or `account_type` in the
  data file, which always states it). `account_label` is free text; if the provider names the
  account or portfolio, that name is used unless you pass `--account-label` (or, in a data
  file, the account's `name` is the label).
- **People:** `person` is initials. Several people can share one store; every key includes it.
- **Dates:** `as_of` is an ISO date (Freetrade: the month end) or a UTC timestamp (Trading 212
  and InvestEngine: the end of the covered range). Timestamps are ISO 8601 UTC. Trading 212
  times are treated as UTC. Where a provider gives only dates (InvestEngine), transactions
  are stamped 00:00:00 UTC and a date range is stored as the whole of its first and last day.
  Scottish Widows contract notes give a time: the Transaction time is taken as UK local time
  and stored as UTC (so 18:50 in October is `17:50:00Z`), on the note's completion date.
- **Money:** `value` and `amount` are always in the account's currency, in pounds, never
  pence. Native prices keep their own currency code in `price_currency`, with `GBX` for pence.
  Amounts are signed from the account's point of view: money in is positive.
- **Exchange rates:** `fx_rate` is stored as the provider prints it. For Trading 212, trades
  and positions give instrument units per pound (pence: 100), and dividends give pounds per
  instrument unit (pence: 0.01).
- **Transaction kinds:** `deposit`, `withdrawal`, `free_shares`, `dividend`, `interest`, `fee`,
  `buy`, `sell`, `corporate_action`, `transfer`. `raw_type` keeps the provider's own wording.
  A `transfer` moves cash between your own portfolios at the same provider, with the other
  portfolio in `counterparty`. It is not money entering or leaving your holdings, so leave
  transfers out when working out deposits and withdrawals (for example for returns).
- **Quantities:** signed for `buy`, `sell` and `corporate_action` (a sell is negative), so
  trades can be replayed. For a `dividend` it is the eligible holding, not a position change.
- **Reported, not derived:** totals are stored as the statement printed them. Consistency
  checks are code, not stored columns, so a failed check never loses the original numbers.
- **Overlapping ranges:** period totals from overlapping date ranges are all kept. Do not
  sum across ranges that overlap.
- **Different documents about the same thing** (for example a monthly statement and an
  annual statement) are stored side by side, never merged, so they can be compared.

## How a run behaves

The store is always loaded, merged by key, sorted by date and rewritten in full, never
appended to. A statement found late therefore lands in its proper place, and re-running
on the same files changes nothing. Each account in a document is applied all-or-nothing.

Every account ends with a status:

| Status | Meaning |
|---|---|
| `ADDED` | New data was stored. |
| `UNCHANGED` | Already stored with identical content. Provenance and label differences do not count. |
| `UPDATED` | Stored data was replaced (only with `--allow-update`). |
| `CONFLICT` | The same statement now parses differently. Nothing is changed unless `--allow-update` is given. |
| `REJECTED` | A hard check failed. Nothing is stored for that account. |
| `EMPTY` | A valid document with nothing to store (a contract note with no transactions). Reported so you know it arrived and was understood; nothing is stored and it does not affect the exit status. |
| `IGNORED` | The file name did not match what the provider expects (directory mode only). |

**Hard checks** reject an account. They cover rows that cannot be parsed, a filename that
disagrees with the statement's contents (directory mode), a missing account reference or
account type, a scheme name that disagrees with `scheme_name`, an unrecognised transaction type
or activity, and the arithmetic: for Freetrade, portfolio equals holdings plus cash and the
positions add up to total holdings; for InvestEngine, every row's running balance. For Scottish
Widows the whole fixed layout of a note is checked (see its notes below). Messages that quote a
row mask it so they can be pasted into a bug report without exposing figures: letters become
`X` and digits `9`, except that an unrecognised InvestEngine activity keeps its words (only the
digits are masked) so you can see what to add. The account-reference and account-type mismatch
messages show both values verbatim so they can be diagnosed: mask them by hand before pasting.

**Soft checks** are printed as `check:` lines and do not stop the data being stored. For
Trading 212 they compare positions plus cash with the account value, each overview figure
with the sum of its transactions, and the dividend and exchange-rate arithmetic. For
InvestEngine they check that each transfer out has a matching transfer in at the other
portfolio (when that portfolio is in the same file) and that quantity times price matches each
purchase. For Scottish Widows they check each ISIN's check digit, that units times price
matches the amount, and report any pages of the PDF that were ignored. A check also reports
transactions dated outside an account's `opened`/`closed` window. Once a soft check proves
reliable on real data it can be promoted to a hard one.

Afterwards the run reports gaps: missing months for monthly providers, or stretches of
dates covered by no statement for date-range providers. Providers whose documents are
individual events (contract notes) have no gap report: a missing note cannot be told from a
day with no activity.

## Provider notes

**Freetrade.** Files are named `<TYPE>-Statement-YYYY-MM.pdf`, for example
`GIA-Statement-2026-10.pdf` (directory mode; a data file accepts any name). Statements give
month-end values only: no prices, no cost basis, no ISIN. Older statements print no account
reference, so pass `--account-ref` (or `account_ref`); if a statement does print one, it must
match. In directory mode each statement is cross-checked against its filename (type and month).

**Trading 212.** In directory mode files must start `Activity-Statement`; the date range is
read from inside the PDF. A PDF can hold more than one account, and each is stored separately
(a data-file source must hold exactly one). The wording used in the transactions list (deposit
methods, free shares, interest, and so on) is mapped to a kind in `RAW_TYPE_KINDS` in
`providers/trading212.py`. An unknown wording is rejected by name rather than guessed, so add
the new wording there with the right kind and re-run. Stock splits are stored as pairs of
`corporate_action` rows with no cash.

**InvestEngine.** The Cash Statement CSV holds one section per portfolio, each with the
headings `Date,Activity,Credit,Debit,Balance`. Every portfolio has its own reference
(`IP...`) and is stored as a separate account, named after the portfolio. The report does not
say whether the portfolios are in an ISA, GIA or pension, so give `--account-type` (or
`account_type`); if one file mixes wrappers, split it first. The file does not carry the
account's own reference, so leave `account_ref` blank in a data file. Each portfolio
contributes its closing cash balance (as the snapshot), its reported opening balance, and its
transactions. It has no holdings and no valuations, because the cash statement does not value
them. The activity wording understood so far is `Opening Balance`, `Payment Received`,
`Transfer in from portfolio ...`, `Transfer out to portfolio ...` and `Purchase of ...`.
`Sale of ...` is assumed to mirror purchases. Any other activity (dividends, fees, and so on)
rejects that portfolio by name, with digits masked, until it is added to
`providers/investengine.py`. Prices are treated as pounds or pence according to which one
matches the amount paid. Only .csv files are read; the quarterly PDFs are listed as ignored.

**Scottish Widows.** Contract notes for a Group Personal Pension, one PDF per transaction
day. In directory mode files are named `YYYY-MM-DD-Contract-Note[-N].pdf`; a data file
accepts any name, so use a glob such as `????-??-??-Contract-Note*.pdf`.

- *Identity.* The account is a `PENSION`; `account_ref` is the **Membership number** printed on
  the note. The scheme name printed on the note is compared with the data file's optional
  `scheme_name` (ignoring case and spacing; a mismatch rejects the file). It is never stored.
  The name on the note is required to be present but is never kept.
- *What a note gives.* A Buy section and/or a Sell section, each with one or more rows. Each row
  becomes a `buy` or `sell` transaction: the fund as `instrument_name`, its ISIN, the units as
  a signed `quantity` (sell negative), `price`, the Charges as `fees`, the printed amount as
  `amount` (buy negative, sell positive), and the Order ID as `external_id`. The timestamp is
  the completion date plus the Transaction time, UK local time converted to UTC. The
  order-placed time is checked but not kept.
- *Pages.* A note may run over several pages (with four rows the "Please note:" text moves to
  page 2) and may be preceded by a covering letter. The page starting `Contract note for` is
  read, later pages are read as part of it until the "Please note:" text is complete, and
  other pages are ignored with a `check:` line. A file is rejected if an ignored page holds
  buy or sell sentences or transaction rows.
- *Empty notes.* A note with neither section is accepted and reported as `EMPTY`.
- *Strict by design.* Anything unexpected rejects the file: another product wording, changed
  column headings, a row that does not parse (a wrapped fund name would show up this way), a
  placed date different from the completion date, buy and sell sections dated differently,
  text after the "Please note:" wording, or two notes in one PDF. This is deliberate, so that
  real notes show what needs relaxing.
- *Assumptions, shown as soft checks.* A buy's amount is taken to equal units times price (the
  header says "amount invested after charges"), and a sell's to equal units times price less
  charges. Pounds or pence for the price is settled from that arithmetic.
- *No gap report.* Notes are events, so `coverage` is `events`.

## Privacy

Statements, data files and the generated tables contain account references, scheme names and
balances. Keep all of them outside the repository (see the
[main README](README.md#privacy-what-must-never-be-committed)). The files in
`tests/ingest/fixtures/` and `docs/examples/` are synthetic.

## Adding a provider

See [docs/adding_a_provider.md](docs/adding_a_provider.md) for the full process, with a tested
toy adapter. In outline:

1. Create `statement_ingester/providers/<name>.py` with a class that has `name`, `version`,
   `coverage` (`"monthly"`, `"ranges"` or `"events"`), a `discoverer`, `read(path)` and a pure
   `parse_text(text)` returning a `ParsedDocument`. `parse_text` must not touch the
   filesystem, so it can be tested without real files. Set `needs_account_type = True` if the
   provider's reports do not say what kind of account they are for, and
   `portfolios_per_account = True` if one file holds several portfolios of one account. The
   adapter does not have to read PDFs: InvestEngine's is a CSV, and `read` simply loads the text.
2. Register the class in `providers/__init__.py`, in `PROVIDERS` (by provider name; stored in
   every row, so never rename it) and in `DOCUMENT_TYPES` (by `<provider>-<document>`,
   kebab-case; the `type:` in a data file).
3. If the file naming differs from the existing schemes, add a `Discoverer` to `discovery.py`.
4. Add synthetic fixtures under `tests/ingest/fixtures/<name>/`, including some `bad_` ones,
   and generate their expected output (see below).
5. Bump `version` whenever the parsing logic changes.

The shared contract tests and the cross-provider isolation tests then cover the new
adapter without further code. Every real-world parse failure should become a fixture
before it is fixed.

## Package layout

```
statement_ingester/
  __main__.py        command line, cross-checks, reporting
  datafile.py        loader and validator for the YAML data file (needs pyyaml)
  models.py          the common data model and the hard consistency checks
  store.py           the four CSV tables: merge, order, de-duplicate, gaps
  discovery.py       finding files and reading hints from their names
  providers/
    __init__.py      registries: PROVIDERS and DOCUMENT_TYPES
    amex.py          converter to the standard CSV
    capitalone.py    converter to the standard CSV (from statement PDFs)
    lloyds.py        converter to the standard CSV
    natwest.py       converter to the standard CSV (from statement PDFs)
    freetrade.py
    investengine.py
    scottishwidows.py
    trading212.py
```

## Tests

```
python -m unittest discover -s tests/ingest -t .
```

The tests use synthetic text in place of PDFs. See [tests/ingest/README.md](tests/ingest/README.md)
for the fixture conventions, how to regenerate expected output, and how to run the optional
regression test against your real statements.

## Known limitations

- Freetrade `as_of` is the end of the statement's month.
- A Freetrade holding name that wraps onto two lines is not always detected. A missing
  ticker raises a soft check, but one layout cannot be detected at all
  (see the `limitation_` fixture).
- The layout of a Trading 212 PDF containing several accounts is assumed, not yet seen.
- InvestEngine: only the wording listed above has been seen. `Sale of` and every other
  activity (dividends, fees) is unverified. The cash statement has no holdings, so a
  portfolio's performance cannot be worked out from it alone. Amounts are assumed to be in
  pounds, and only transfers between portfolios in the same file can be cross-checked.
- Scottish Widows: contract notes carry no holdings, so units held cannot be verified until
  benefit statements are ingested; a missing note cannot be detected (no gap report); the
  units-times-price relationship for buys and sells is an assumption (soft check); a fund name
  that wraps onto a second line would be rejected rather than joined (never seen).
- Trading 212 "settled cash" is ignored; only the cash figure is stored.
- Nothing yet verifies positions by replaying trades from one statement to the next, or
  reconciles documents against each other.
- Freetrade positions have no ISIN, so matching them to other providers' holdings will need
  a hand-maintained instrument mapping.
- Opened and closed dates exist only in the data file and only drive a soft check: there is
  no accounts registry, so gap reports cannot know when an account opened or closed.
- The filename-versus-contents checks exist in directory mode only.
