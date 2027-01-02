# Extractors

Standalone scripts that turn an incoming statement format (usually PDF) into CSV
files that the [financial flow analyser](README.flow_analyser.md)
can load. They run before the analyser: the analyser's loaders read the CSV, not the
original file.

| Script | Input | Output | Analyser type |
|---|---|---|---|
| [`extract_natwest.py`](extractors/extract_natwest.py) | NatWest account statements, monthly PDFs | one CSV per UK tax year, in the Lloyds column layout | none: `bank-natwest` uses `statement_ingester/providers/natwest.py` |
| [`extract_capitalone.py`](extractors/extract_capitalone.py) | Capital One UK credit card statements, monthly PDFs | one CSV per UK tax year, six columns (below) | none: the analyser now uses `statement_ingester/providers/capitalone.py` |

## Conventions

Every script in `extractors/` follows these conventions.

- **Standalone.** One file that depends only on the standard library and, where
  needed, `pdfplumber` or `pdftotext`. It imports nothing from the rest of the repo, so
  it can be copied and run anywhere.
- **Strict first.** Anything unexpected is an error; nothing that looks like data is
  silently skipped. Each script checks its output against the totals and balances the
  source document prints, and writes no output at all if any check fails.
- **Safe to paste.** Error messages never contain account numbers, sort codes or
  amounts. Output is cleartext by default; `--mask` replaces letters with `X` and digits
  with `9` in anything that quotes the source (file names, text), so it can be shared.
- **Real data stays outside the repo.** Run the scripts on files kept elsewhere and
  write their output elsewhere. See the privacy section of the main [README](README.md).
- **Tested without the real input.** Parsing logic is separate from file reading, so the
  tests feed it plain text and synthetic fixtures. No PDF is needed to run them.

## extract_natwest.py

Reads the monthly NatWest statements for **one account**, checks them, and writes one CSV
for each UK tax year (6 April to 5 April) that has transactions. A statement that spans
6 April contributes rows to both years. A partial year is normal: a CSV holds whatever
statements exist, and is rebuilt by rerunning with all the PDFs.

Developed against NatWest savings account statements. Requires Python 3.12 and
`pip install pdfplumber`.

### Running it

```
python extractors/extract_natwest.py PDF_OR_DIR [PDF_OR_DIR ...] --output-dir OUT
```

For example, with all of one account's statements in a directory outside the repo:

```
python extractors/extract_natwest.py ~/finance/natwest-pdfs --output-dir ~/finance/data
```

| Option | Meaning |
|---|---|
| `PDF_OR_DIR` | PDF files and/or directories (searched for `*.pdf`, not recursively). Give all of one account's statements together; order does not matter. |
| `--output-dir`, `-o` | Where to write the CSVs (created if needed). Files are overwritten. |
| `--prefix` | File name prefix. Default `NatWest`, giving `NatWest_2025-2026.csv`. |
| `--tax-year YYYY-YYYY` | Write only this year (repeatable). All PDFs are still read, since statements chain by balance. |
| `--mask` | Mask file names and quoted statement text in the output. |
| `--oldest-first` | Write rows oldest first. The default is newest first, which is what the analyser's verification expects. |

One statement, or a directory of many, works the same way. It prints a line per
statement, then the CSV files it wrote.

### What it checks

Per statement:

- each amount equals the change in the printed running balance, which also decides
  whether it is a credit or a debit;
- credits and debits sum to the statement's Paid In and Withdrawn figures;
- BROUGHT FORWARD equals Previous Balance, and the last balance equals New Balance;
- dates lie inside "Period Covered" and do not go backwards;
- the account and sort code are the same on every page, and the page numbering is
  complete;
- every transaction has a recognised type (below).

Across statements: the closing balance of each must equal the opening balance of the next
(this catches a missing month), two statements may not start on the same day, and all
must be for one account. A gap of more than 7 days between periods is a warning.

### The CSV

The columns are the same as the Lloyds export: `Transaction Date` (DD/MM/YYYY),
`Transaction Type`, `Transaction Description`, `Sort Code`, `Account Number`,
`Debit Amount`, `Credit Amount`, `Balance`.

NatWest statements have no type column, so the type is the leading phrase of the
description. The recognised phrases are in `KNOWN_TYPES` at the top of the script:

| Type | Notes |
|---|---|
| `OnLine Transaction` | |
| `Automated Credit` | payments in |
| `Interest` | the printed text is `<DDMON> GRS <account number>`; the number must match the account and is then dropped, so the stored description is `<DDMON> GRS` |

An unrecognised phrase is an error that quotes the start of the description. To add one,
put the phrase in `KNOWN_TYPES`, add a row using it to the fixture, and add a test.

### Limits

- Exactly one page of each statement may hold the transaction table. A statement with more
  is rejected, not truncated.
- Every transaction must print a balance.
- Only savings account statements have been seen. A current account may lay out its
  statements differently.

### Tests

The tests are in `tests/extractors/test_natwest_extract.py`, with the synthetic fixture
`tests/extractors/fixtures/natwest/clean_savings.txt`. Run them from the repo root:

```
python -B -m unittest tests.extractors.test_natwest_extract -v     # just this script
python -m unittest discover -s tests/extractors -t .               # all extractor tests
```

The fixture is a made-up statement in the text layout `pdfplumber` produces. The bad cases
are built by editing the clean text in memory, so each test states exactly what it breaks.
They cover the parsing, every reconciliation check, the privacy of error messages, tax-year
splitting and the CSV layout.

Each real-world failure becomes a fixture or test case before the fix is made. Use
`python -B` (or delete `__pycache__`) after editing a file within the same second, since
a stale bytecode file can make a test run the old code.

## extract_capitalone.py

Reads Capital One UK credit card statements, checks them, and writes one CSV for each UK
tax year (6 April to 5 April, by **posting date**) that has transactions. A statement that
spans 6 April contributes rows to both years. A partial year is normal at either end: a CSV
holds whatever statements exist, and is rebuilt by rerunning with all the PDFs.

Developed against statements from 2020 to 2026. Requires Python 3.12 and
`pip install -r requirements.txt`. The `pdfplumber` version is pinned because the script
depends on its text and word positions.

### Running it

```
python extractors/extract_capitalone.py PDF_OR_DIR [PDF_OR_DIR ...] --output-dir OUT
```

For example:

```
python extractors/extract_capitalone.py ~/finance/capitalone-pdfs --output-dir ~/finance/data
```

| Option | Meaning |
|---|---|
| `PDF_OR_DIR` | PDF files and/or directories (searched for `*.pdf`, not recursively). Give all the statements together; order does not matter. |
| `--output-dir`, `-o` | Where to write the CSVs (created if needed). Files are overwritten. Without it, one CSV holding every row goes to stdout. |
| `--prefix` | File name prefix. Default `CapitalOne`, giving `CapitalOne-2025-2026.csv`. |
| `--tax-year YYYY-YYYY` | Write only this year (repeatable). All PDFs are still read and checked, since statements chain by balance. |
| `--mask` | Mask file names in messages (letters to `X`, digits to `9`). |

It prints a line per CSV written (rows and posting-date range), and
`N statements, M rows read` on stderr. If anything fails it writes nothing, prints each
problem on stderr, and exits 1.

### How credits are told from debits

Each transaction page prints `Paid in` and `Paid out` column headings. The script finds
them, and an amount is a credit or a debit according to which heading its right edge is
under (within 25 points). Refunds, reversals and other credits are therefore credits
whatever their wording. A page with transactions but no headings, or an amount under
neither heading, is an error.

### What it checks

Per statement:

- every line starting `DD Mon` parses as a transaction, and none is skipped;
- there is exactly one `STATEMENT TOTALS` line (Paid in, then Paid out), one
  `Previous Balance` line and one `NEW CLOSING BALANCE` line (page 1's summary line
  `Previous balance` is ignored; negative, i.e. credit, balances are handled);
- credits sum to Paid in and debits sum to Paid out;
- previous balance + paid out − paid in = closing balance.

Across statements: no two share a statement date, and each closing balance equals the next
statement's previous balance. This catches a missing month.

Error messages contain file names, page and line numbers, never statement text or amounts.

### The CSV

| Column | Meaning |
|---|---|
| `statement_date` | Statement date (`YYYY-MM-DD`) |
| `posting_date` | Date posted; decides the tax year |
| `transaction_date` | Date of the purchase, where the line has "on DD Mon"; otherwise empty |
| `description` | Merchant and location |
| `credit` | Amount paid in (refunds, payments), else empty |
| `debit` | Amount paid out (purchases), else empty |

Rows are in statement date order, then in the order printed. Amounts have two decimals,
no currency sign. The analyser no longer reads this layout.

### Limits

- Only the layout seen in 2020 to 2026 is supported. In older statements (2014 to 2019)
  the transactions start on page 1 beside a panel of rates, and a transaction line has text
  appended. These are rejected with an error, not misread.
- The year is inferred from the statement date; this works because a statement covers
  about a month.
- The totals check proves the rows add up, not that each description is right.

### Earlier versions

Before the column-based classification, a credit was recognised only by the text
"Direct Debit Payment", so refunds were recorded as debits. Rerunning over 2020-03 to
2026-05 moved 158 rows from `debit` to `credit` and changed nothing else. CSVs made by the
older script should be regenerated.

### Tests

The tests are in `tests/extractors/test_capitalone_extract.py`, with a synthetic fixture,
`tests/extractors/fixtures/capitalone/clean.txt`. Each fixture line is `x1|text`, where
`x1` is the right edge of the line, and `#headings A B` gives the heading positions. Pages
are separated by form feeds. The fixture has the unnumbered boilerplate page, a refund,
and the totals and balance lines. Run them from the repo root:

```
python -B -m unittest tests.extractors.test_capitalone_extract -v
python -m unittest discover -s tests/extractors -t .
```

They cover parsing, column classification, each reconciliation check, negative balances,
the privacy of error messages, the chain check, tax-year splitting and masking. Bad cases
are built by editing the clean fixture, so each test states what it breaks.

## Adding a script

1. Put the standalone script in `extractors/`, named `extract_<source>.py`.
2. Add its tests as `tests/extractors/test_<source>_extract.py` with fixtures in
   `tests/extractors/fixtures/<source>/`. Import the script with
   `from extractors import extract_<source>`.
3. Add a row to the table at the top and a section like the one above: input, running
   it, checks, CSV layout, limits, tests.
