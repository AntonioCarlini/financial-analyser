# Financial tools

Personal tools for working with UK financial records. The repository has two main
parts. The analyser uses the ingester's converters for some bank and card downloads.

| Part | What it is for | Start here |
|---|---|---|
| **Financial flow analyser** | Money flows: bank accounts and credit cards. Categorises transactions, produces monthly income and expenditure summaries, and splits transactions between owners for shared finances. | [README.flow_analyser.md](README.flow_analyser.md) |
| **Statement ingester** | Investments and pensions: reads statements (PDF) from different providers and turns them into uniform, date-ordered CSV tables, so the performance of an individual GIA, ISA or pension can be checked and analysed, and consolidated across providers and people. | [README.statement_ingester.md](README.statement_ingester.md) |

The analyser looks at where money goes. The ingester looks at what money in investment
and pension accounts is doing. The ingester's investment tables are designed to feed later
analysis tools, but nothing consumes them yet. Separately, it converts Lloyds, Amex, Capital One
and NatWest data to the [standard CSV format](docs/standard_csv_format.md), which the analyser reads.

## Repository layout

```
docs/                                documentation and examples

extractors/                          standalone scripts: statement PDFs -> CSV for the analyser
tests/extractors/                    tests for the extractors (see README.extractors.md)

flow_analyser/                       money flow analyser package (core, loaders, validators)

flow-analyser.py                     analyser: main script
flow-analyser-control-file-checker.py
                                     analyser: strict validator for control.yaml
find-specified-transactions.py       analyser: find transactions above/below a threshold
standard_csv.py                      reads and writes the standard CSV (ingester and analyser)

inspect_pdf.py                       look at a PDF's metadata and text layer (masked output available)

scripts/                             small permanent tools, such as `inspect_pdf.py`. See [README.scripts.md](README.scripts.md).
tests/scripts/                       tests for those tools

statement_ingester/                   ingester package (providers, store, CLI)
tests/ingest/                        tests for the ingester (see its README)

scripts/                             helper scripts
```

Each component's README says how to run it and what it needs. In outline:

- Python 3.12 (what the code is developed on).
- Install the Python dependencies with `pip install -r requirements.txt`. That covers
  `pdfplumber` (pinned, because the extractors depend on its text layout output),
  `pypdf` and `PyYAML`.
- To run the tests, use `pip install -r requirements-dev.txt` instead. It includes
  everything above, plus `reportlab`, which is used only to regenerate the synthetic
  PDF fixtures.

## Tests

The tests use the standard library `unittest`, so no extra dependency is needed (pytest
will also run them). Each area keeps its tests and fixtures in its own directory under
`tests/`.

```
python -m unittest discover -s tests -t .            # everything
python -m unittest discover -s tests/ingest -t .     # just the statement ingester
python -m unittest discover -s tests/extractors -t .  # just the extractors
```

The `-t .`: it stops `tests/` from shadowing real packages on the import path.

## Privacy: what must never be committed

This repository handles confidential financial data. Do not commit:

- real statements (PDF or CSV), in any directory;
- anything the tools generate from them: ingester stores, reports, extracted text;
- the "corpus" and "golden" directories used by the optional real-statement regression
  test (they hold real figures);
- control and data files that contain real account details, unless you have checked them.

Keep real data and generated output in a directory outside the repository. Test fixtures
in this repository are synthetic and contain no real statement text.

## Licence

See [LICENSE](LICENSE).