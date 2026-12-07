#!/usr/bin/env python3
"""Inspect a PDF: metadata, text-layer check, table detection, optional masked preview.

This script searches the supplied PDF for a usable text layer, to allow examination
of how the text is laid out. It also checks whether the table detector finds anything.
It is also incorporates a safe way to show a statement to a third party: with --mask every
letter becomes X and every digit 9, so the layout, column alignment and punctuation survive
text is obscured.

It only reads: it never modifies the PDF, and it writes a file only when --save-text is given.

For every run it reports the page count and document metadata, then one line per
page with the number of non-blank lines, the number of non-whitespace characters
and the number of tables found, which shows whether a page is a scanned image (no text),
a data page, or a boilerplate page.

If no page has any text, it warns that the PDF probably has no text layer.

It then prints a preview of the first N non-blank lines of the first M pages, optionally masked, and
optionally the tables pdfplumber detects on those pages.

Separately, it can dump the full layout-preserved text of every page to a file for local grepping.

pypdf supplies the page count and metadata.

pdfplumber extracts the text with layout=True, which uses character positions to keep columns aligned (the
property that matters for statements), and runs its table finder.

Text and tables are extracted once per page and reused.

Layout mode pads the output with whitespace-only lines; these are dropped before the line limit is applied, so --lines counts real content.

Everything is read before anything is printed, so a failure produces a one-line error and no partial output.

Masking is applied to the printed output only, after extraction, and keeps whitespace and punctuation.

Exit status is 0 on success and 1 if the file is not found or cannot be read (corrupt, encrypted, not a PDF).

Usage:
    python scripts/inspect_pdf.py statement.pdf
    python scripts/inspect_pdf.py statement.pdf --mask --lines 40
    python scripts/inspect_pdf.py statement.pdf --save-text out/statement.txt

| Option             | Default  | What it does                                                        |
|--------------------|----------|---------------------------------------------------------------------|
| `pdf`              | required | Path to the input PDF.                                              |
| `--mask`           | off      | Mask the file name, metadata, preview and tables (letters->X,       |
|                    |          | digits->9), and any path echoed in messages. Does not apply to      |
|                    |          | --save-text.                                                        |
| `--lines N`        | 30       | Non-blank lines to preview per page.                                |
| `--pages N`        | 1        | Number of pages to preview, counting from the first.                |
| `--tables`         | off      | Also print the tables pdfplumber extracts from each previewed page. |
| `--save-text FILE` | none     | Write the full unmasked layout text of all pages to FILE. It stays  |
|                    |          | local, so don't paste it anywhere.                                  |

Requires: pip install -r requirements.txt  (pypdf, pdfplumber)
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
    """Replace letters with X and digits with 9, keeping spacing and punctuation.

    Matches any Unicode letter (so accented names are masked too), not just A-Za-z.
    """
    line = re.sub(r"[^\W\d_]", "X", line)
    return re.sub(r"\d", "9", line)


def show(s: str, masked: bool) -> str:
    """Return s, masked if requested."""
    return mask(s) if masked else s


def non_blank_lines(text: str) -> list[str]:
    """Layout mode pads with whitespace-only lines; drop them."""
    return [ln.rstrip() for ln in text.splitlines() if ln.strip()]


def read_pdf(path: Path):
    """Read everything needed up front: (metadata, [(text, tables), ...])."""
    reader = PdfReader(path)
    metadata = reader.metadata
    pages = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text(layout=True) or ""
            tables = page.extract_tables()
            pages.append((text, tables))
    return metadata, pages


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
        print(f"Error: file not found: {show(str(args.pdf), args.mask)}", file=sys.stderr)
        return 1

    try:
        metadata, pages = read_pdf(args.pdf)
    except Exception as exc:  # corrupt, encrypted, not a PDF, ...
        # Only the exception type: its message may quote file contents or paths.
        print(f"Error: cannot read PDF ({type(exc).__name__})", file=sys.stderr)
        return 1

    print(f"File:     {show(args.pdf.name, args.mask)}")
    print(f"Pages:    {len(pages)}")
    print(f"Metadata: {show(str(metadata), args.mask)}")
    print()

    total_chars = 0
    for i, (text, tables) in enumerate(pages):
        n_lines = len(non_blank_lines(text))
        n_chars = sum(1 for c in text if not c.isspace())
        total_chars += n_chars
        print(f"Page {i + 1}: {n_lines} non-blank lines, {n_chars} chars, "
              f"{len(tables)} table(s) found")
    if total_chars == 0:
        print("WARNING: no extractable text on any page (scanned image?)")
    print()

    label = "masked preview" if args.mask else "preview"
    for i, (text, tables) in enumerate(pages[: args.pages]):
        print(f"=== page {i + 1} {label} (first {args.lines} lines) ===")
        lines = non_blank_lines(text)
        for line in lines[: args.lines]:
            print(show(line, args.mask))
        if len(lines) > args.lines:
            print(f"... ({len(lines) - args.lines} more non-blank lines not shown)")
        print()

        if args.tables:
            for t_idx, table in enumerate(tables):
                print(f"--- page {i + 1} table {t_idx + 1} ({len(table)} rows) ---")
                for row in table:
                    cells = ["" if c is None else str(c).replace("\n", " ") for c in row]
                    print(show(" | ".join(cells), args.mask))
                print()

    if args.save_text:
        all_text = [f"--- page {i + 1} ---\n{text}" for i, (text, _) in enumerate(pages)]
        args.save_text.parent.mkdir(parents=True, exist_ok=True)
        args.save_text.write_text("\n\n".join(all_text), encoding="utf-8")
        print(f"Saved full text to {show(str(args.save_text), args.mask)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
