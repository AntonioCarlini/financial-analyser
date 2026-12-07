#!/usr/bin/env python3
"""Generate the synthetic PDF used by test_inspect_pdf.py.

Run by hand, rarely: the resulting PDF is committed, so the tests need no
extra dependency. Everything in it is fake, but deliberately looks sensitive
(a name with accents, an account number, a date, an amount) in the file name,
the metadata, the body text and a table, so that a --mask run that leaks any
of them can be caught.

Requires (dev only): pip install reportlab
"""
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).with_name("Statement-Zoe-12345678.pdf")

BODY = [
    "Zoë Núñez",
    "Account 12345678",
    "Statement date 12/03/2026",
    "Closing balance £1,234.56",
]

TABLE = [
    ["Date", "Description", "Amount"],
    ["12/03/2026", "Zoë Núñez", "£1,234.56"],
    ["13/03/2026", "Acct 12345678", "£10.00"],
]


def main() -> None:
    # invariant=1 omits timestamps so regenerating gives identical bytes
    c = canvas.Canvas(str(OUT), pagesize=A4, invariant=1)
    c.setAuthor("Zoë Núñez")
    c.setTitle("Synthetic statement for tests")
    c.setSubject("Account 12345678")

    # page 1: text plus a ruled table (pdfplumber needs lines to find one)
    _, height = A4
    c.setFont("Helvetica", 10)
    y = height - 60
    for line in BODY:
        c.drawString(50, y, line)
        y -= 16

    xs = [50, 200, 350, 500]
    top = y - 10
    ys = [top - 20 * i for i in range(len(TABLE) + 1)]
    c.grid(xs, ys)
    for r, row in enumerate(TABLE):
        for col, text in enumerate(row):
            c.drawString(xs[col] + 5, ys[r] - 14, text)
    c.showPage()

    # page 2: boilerplate with nothing sensitive
    c.setFont("Helvetica", 10)
    c.drawString(50, height - 60, "This page intentionally contains only boilerplate.")
    c.showPage()

    c.save()
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
