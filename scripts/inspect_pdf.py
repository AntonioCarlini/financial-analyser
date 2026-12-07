#!/usr/bin/env python3
"""Inspect a PDF: metadata, text-layer check, table detection, optional masked preview.

This script searches the supplied PDF for a usable text layer, to allow examination
of how the text is laid out. It also checks whether the table detector finds anything.
It is also incorporates a safe way to show a statement to a third party: with --mask every
letter becomes X and every digit 9, so the layout, column alignment and punctuation survive
text is obscured.

It only reads: it never modifies the PDF, and it writes a file only when --save-text is given.

For every run it reports the page count and document metadata, then one line per
page with the number of characters of extracted text and the number of tables
found, which shows at a glance whether a page is a scanned image (0 characters),
a data page, or a boilerplate page. It then prints a preview of the first N
non-blank lines of the first M pages, optionally masked, and optionally the
tables pdfplumber detects on those pages. Separately, it can dump the full
layout-preserved text of every page to a file for local grepping.

pypdf supplies the page count and metadata. pdfplumber extracts the text with
layout=True, which uses character positions to keep columns aligned, and runs its table finder.
Layout mode pads the output with whitespace-only lines; these are dropped before the line
limit is applied, so --lines counts real content. Masking is applied to the
printed output only, after extraction, and keeps whitespace and punctuation.

Exit status is 0 on success and 1 if the file is not found.

Usage:
    python scripts/inspect_pdf.py statement.pdf
    python scripts/inspect_pdf.py statement.pdf --mask --lines 40
    python scripts/inspect_pdf.py statement.pdf --save-text out/statement.txt

| Option             | Default  | What it does                                                        |
|--------------------|----------|---------------------------------------------------------------------|
| `statement.pdf     | required | Path to the input PDF.                                              |
| `--mask`           | off      | Mask the file name, metadata, preview and tables (letters->X,       |
|                    |          | digits->9). Does not apply to --save-text.                          |
| `--lines N`        | 30       | Non-blank lines to preview per page.                                |
| `--pages N`        | 1        | Number of pages to preview, counting from the first.                |
| `--tables`         | off      | Also print the tables pdfplumber extracts from each previewed page. |
| `--save-text FILE` | none     | Write the full unmasked layout text of all pages to FILE. It stays  |
|                    |          | local, so don't paste it anywhere.                                  |

Requires: pip install pypdf pdfplumber
"""
import argparse
import logging
import re
import sys
from pathlib import Path

import pdfplumber
from pypdf import PdfReader


logging.getLogger("pdfminer").setLevel(logging.ERROR)  # silence FontBBox noise


def mask(line: str) -> str:
    """Replace letters with X and digits with 9, keeping spacing and punctuation."""
    line = re.sub(r"[A-Za-z]", "X", line)
    return re.sub(r"\d", "9", line)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect a PDF's metadata and text layer.")
    parser.add_argument("pdf", type=Path, help="path to the input PDF")
    parser.add_argument("--mask", action="store_true",
                        help="print a masked preview (letters->X, digits->9) that is safe to share")
    parser.add_argument("--lines", type=int, default=30,
                        help="number of lines per page to preview (default: 30)")
    parser.add_argument("--pages", type=int, default=1,
                        help="number of pages to preview (default: 1)")
    parser.add_argument("--tables", action="store_true",
                        help="also print the tables pdfplumber extracts from each previewed page")
    parser.add_argument("--save-text", type=Path, metavar="FILE",
                        help="write full layout-preserved text of all pages to FILE (stays local)")
    args = parser.parse_args()

    if not args.pdf.is_file():
        print(f"Error: file not found: {args.pdf}", file=sys.stderr)
        return 1

    # --- pypdf: page count and metadata ---
    reader = PdfReader(args.pdf)
    print(f"File:     {args.pdf.name}")
    print(f"Pages:    {len(reader.pages)}")
    print(f"Metadata: {reader.metadata}")
    print()

    # --- pdfplumber: text layer, tables, preview ---
    all_text = []
    with pdfplumber.open(args.pdf) as pdf:
        for i, page in enumerate(pdf.pages):
            text = page.extract_text(layout=True) or ""
            all_text.append(f"--- page {i + 1} ---\n{text}")
            tables = page.extract_tables()
            print(f"Page {i + 1}: {len(text)} chars, {len(tables)} table(s) found")

        print()
        for i, page in enumerate(pdf.pages[: args.pages]):
            text = page.extract_text(layout=True) or ""
            label = "masked preview" if args.mask else "preview"
            print(f"=== page {i + 1} {label} (first {args.lines} lines) ===")
            # layout=True pads with whitespace-only lines; drop them before limiting
            lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
            for line in lines[: args.lines]:
                print(mask(line) if args.mask else line)
            if len(lines) > args.lines:
                print(f"... ({len(lines) - args.lines} more non-blank lines not shown)")
            print()

            if args.tables:
                for t_idx, table in enumerate(page.extract_tables()):
                    print(f"--- page {i + 1} table {t_idx + 1} ({len(table)} rows) ---")
                    for row in table:
                        cells = ["" if c is None else str(c).replace("\n", " ") for c in row]
                        out = " | ".join(cells)
                        print(mask(out) if args.mask else out)
                    print()

    if args.save_text:
        args.save_text.parent.mkdir(parents=True, exist_ok=True)
        args.save_text.write_text("\n\n".join(all_text), encoding="utf-8")
        print(f"Saved full text to {args.save_text}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
