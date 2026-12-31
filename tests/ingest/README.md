# Tests for `statement_ingester`

Everything in this directory tests the statement ingester (provider statements -> consolidated
CSVs) and nothing else. Tests for other parts of the repo belong in their own sibling directory
(`tests/<area>/`), with their own fixtures.

Run:

    python -m unittest discover -s tests/ingest -t .     # just the ingester
    python -m unittest discover -s tests -t .             # everything

(`-t .` matters: it keeps `tests/` from shadowing real packages on the import path.)

## Layers

| File | Tests | Depends on |
|---|---|---|
| `test_parsers.py` | each provider's `parse_text`: golden output + rules every provider must obey | fixtures only |
| `test_store.py` | merge / ordering / idempotence / provider isolation of the CSV store | model classes |
| `test_cli.py` | directory mode (`python -m statement_ingester DIR ...`) end to end, with text standing in for PDFs | fixtures |
| `test_datafile.py` | the data-file loader and validator: the good case, relative paths, every rejection, YAML hints, all problems reported together, no file contents in messages | synthetic empty files in a temporary directory |
| `test_cli_datafile.py` | data-file mode through `main()` with a toy adapter and a fake store (orchestration only: one store, one save, one summary, constraints, mismatches, the `prepare()` scheme check, dry run) | no fixtures, no real store |
| `test_registry.py` | `PROVIDERS` and `DOCUMENT_TYPES` agree, document-type naming, every discoverer is a `Discoverer` | the registries |
| `test_scottishwidows.py` | the Scottish Widows rules stated outright: signs, UK-to-UTC times, pence versus pounds, soft notes, each rejection and its masked message, covering letters, notes continued over pages, empty notes, the discoverer | fixtures |
| `test_scottishwidows_cli.py` | Scottish Widows through the real data-file CLI, adapter and store, with `extract_text` patched to read a dummy file as text: EMPTY status, no gap report for `events` coverage, idempotent re-run, `scheme_name` match and mismatch, wrong Membership number | fixtures |
| `test_private_corpus.py` | your real statements against previously blessed output (skipped unless configured) | your files |
| `support.py` | not tests: `parse()` applies the `--account-type` fallback (`ISA`) for providers that need it; `canonical()` and `dump()` give the format-independent view that goldens pin | |

Which file to add a test to: behaviour that goes through the real store belongs in an
end-to-end file like `test_scottishwidows_cli.py`; orchestration and constraint wording in
`test_cli_datafile.py`; directory mode in `test_cli.py`; rules specific to one adapter in a
`test_<provider>.py` of its own.

## Fixtures

`fixtures/<provider>/NAME.txt` is synthetic text laid out like the text the adapter receives
(the extracted PDF text, or the CSV itself), with `NAME.expected.json` beside it. `<provider>`
must be a key in `statement_ingester.providers.PROVIDERS`. Never put real statement text here.
For providers whose reports do not say what kind of account they are (`needs_account_type`),
the tests apply `ISA`, as `--account-type ISA` would. Fixtures need not be PDF text:
InvestEngine's are CSV. A multi-page document marks its page boundaries the way the adapter's
`extract_text` does: Scottish Widows joins pages with a `--- page break ---` line.

- `bad_*`        must be rejected
- `notes_*`      must be accepted but raise soft check notes (any soft note, including
                 "other pages ignored", puts a fixture here)
- `limitation_*` documents a known gap (parses "cleanly" but not correctly)
- anything else  must be completely clean

Rule: every real-world parse failure becomes a fixture *before* the fix.

The contract tests in `test_parsers.py` hold every provider to the same rules, for example
that accepted documents are well formed and that `as_of` is a valid date, except for an
adapter with `coverage = "events"` (contract notes), which has no snapshot and so `as_of` is
`None`.

After an intentional parser change:

    INGEST_UPDATE_GOLDEN=1 python -m unittest tests.ingest.test_parsers

then review the `.expected.json` diff in git. Generating the files blesses whatever the code
does now, so read them: signs, counts, dates, times.

When the shared model gains a field that the canonical dump includes, every provider's expected
files gain a key. Check that nothing else moved:

    git diff -U0 -- 'tests/ingest/fixtures/*/*.expected.json' \
      | grep '^[+-]' | grep -v '^+++\|^---' | grep -v '"new_field": null'

This should print nothing.

## Test your tests

Deliberately break the code and confirm the suite notices: flip a sign, delete a check, remove
a comparison. Anything that survives is a missing test. Remember that Python caches bytecode by
file time and size, so after a same-size edit run with `python -B` or delete `__pycache__`, or
you may be testing the old code.

## Real statements (optional)

    export INGEST_CORPUS=~/statements-corpus     # a sub-folder per provider, holding real files (symlinks fine)
    export INGEST_GOLDEN=~/statements-golden     # OUTSIDE the repo: holds your real figures
    INGEST_UPDATE_GOLDEN=1 python -m unittest tests.ingest.test_private_corpus   # bless, then read the output
    python -m unittest tests.ingest.test_private_corpus                          # thereafter
