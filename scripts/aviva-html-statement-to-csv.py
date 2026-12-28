#!/usr/bin/env python3
"""Convert a saved Aviva contributions page (HTML) to CSV on stdout.

Warnings go to stderr. Exit status: 0 clean, 1 warnings, 2 unusable input.
"""

import argparse
import csv
import re
import sys
from datetime import datetime
from html.parser import HTMLParser

FORM_ID = "transactions-form-page-size"
FIELDS = ["Contribution type", "Who paid", "Amount (Net)", "Amount (Gross)"]
KEYWORDS = re.compile(r"\b(Amount|Net|Gross)\b")
AMOUNT = re.compile(r"([-−]?)\s*£\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d{2})?")
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


class Statement(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.warnings = []
        self.forms = 0
        self.state = "preamble"  # -> data -> done
        self.date = None
        self.block = None  # the transaction <ul> being read
        self.title = None  # last item title seen
        self.rows = []  # (date, {title: value})
        self.period = ""
        self.section = ""
        self.totals = []  # (section, title, value)

    def warn(self, message, line=None):
        self.warnings.append(f"line {line or self.getpos()[0]}: {message}")

    def inside(self, key):
        return any(node.get(key) for node in self.stack)

    def check_words(self, text):
        if self.block is None and not self.inside("summary"):
            found = sorted(set(KEYWORDS.findall(text)))
            if found:
                snippet = " ".join(text.split())[:60]
                self.warn(f"{', '.join(found)} outside a known block: {snippet!r}")

    def handle_starttag(self, tag, attrs):
        attrs = {k: v or "" for k, v in attrs}
        classes = attrs.get("class", "").split()
        node = {"tag": tag, "line": self.getpos()[0]}

        if tag == "form" and attrs.get("id") == FORM_ID:
            self.forms += 1
            node["start_form"] = True
        if tag == "div" and "framework-wrapper" in classes and self.state == "data":
            self.state = "done"

        if tag == "p" and attrs.get("data-qa-text") == "transactionDate":
            if self.state == "data":
                node.update(kind="date", text=[])
        elif tag == "ul" and "m-data-group" in classes:
            if self.state == "data" and self.date and self.block is None:
                self.block = {}
                node["kind"] = "block"
        elif tag == "h3" and attrs.get("data-qa-heading") == "paymentSummary":
            for parent in reversed(self.stack):
                if parent.get("card"):
                    parent["summary"] = True
                    break
            node.update(kind="period", text=[])
        elif "m-data-group-item__title" in classes:
            node.update(kind="title", text=[])
        elif "m-data-group-item__data" in classes:
            node.update(kind="value", text=[])
        elif tag == "p" and "a-heading" in classes and self.inside("summary"):
            node.update(kind="section", text=[])
        elif tag == "div" and "m-card" in classes:
            node["card"] = True

        if tag not in VOID:
            self.stack.append(node)
        for value in attrs.values():
            self.check_words(value)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                closed = self.stack[i:]
                del self.stack[i:]
                for node in reversed(closed):
                    self.finish(node)
                return

    def handle_data(self, data):
        for node in self.stack:
            if "text" in node:
                node["text"].append(data)
        self.check_words(data)

    def handle_comment(self, data):
        self.check_words(data)

    def finish(self, node):
        if node.get("start_form") and self.state == "preamble":
            self.state = "data"
        kind = node.get("kind")
        if kind is None:
            return
        text = " ".join("".join(node.get("text", [])).split())
        line = node["line"]
        if kind == "date":
            self.date = parse_date(text)
            if not self.date:
                self.warn(
                    f"unreadable date {text!r}; entries under it are skipped", line
                )
        elif kind == "title":
            self.title = text
        elif kind == "value":
            if self.block is not None:
                if self.title in self.block or self.title not in FIELDS:
                    self.warn(f"unexpected or repeated item {self.title!r}", line)
                self.block[self.title] = text
            elif self.inside("summary"):
                self.totals.append((self.section, self.title, text))
            self.title = None
        elif kind == "block":
            missing = [f for f in FIELDS if f not in self.block]
            if missing:
                self.warn(f"entry is missing {', '.join(missing)}", line)
            self.rows.append((self.date, self.block))
            self.block = None
        elif kind == "period":
            self.period = text
        elif kind == "section":
            self.section = text


def parse_date(text):
    for fmt in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def amount(text, statement, context):
    """'£1,234.50' -> '1234.50'; '-' or missing -> ''."""
    if text in ("", "-"):
        return ""
    m = AMOUNT.fullmatch(text)
    if not m:
        statement.warnings.append(
            f"{context}: unreadable amount {text!r}, copied as is"
        )
        return text
    sign = "-" if m[1] else ""
    return sign + m[2].replace(",", "") + (m[3] or ".00")


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("file", nargs="?", help="saved HTML page (default: stdin)")
    p.add_argument(
        "--show-total",
        action="store_true",
        help="show only the contribution summary, not the CSV",
    )
    args = p.parse_args()

    if args.file:
        with open(args.file, "rb") as f:
            raw = f.read()
    else:
        raw = sys.stdin.buffer.read()
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        source = raw.decode("cp1252", errors="replace")

    st = Statement()
    st.feed(source)
    st.close()

    fatal = None
    if args.show_total:
        if not st.totals:
            fatal = "no contribution summary found"
    elif st.forms != 1:
        fatal = f"expected form {FORM_ID!r} exactly once, found {st.forms}"
    elif st.state != "done":
        fatal = "end marker (div class framework-wrapper) not found after the form"
    elif not st.rows:
        fatal = "no entries found"

    if not fatal:
        if args.show_total:
            print(st.period)
            previous = None
            for section, title, value in st.totals:
                if section != previous:
                    print(f"\n{section}")
                    previous = section
                print(f"  {title}: {value}")
        else:
            out = csv.writer(sys.stdout, lineterminator="\n")
            out.writerow(["date", "Contribution Type", "Who Paid", "Net", "Gross"])
            # stable sort: entries on the same day stay in HTML order
            for date, item in sorted(st.rows, key=lambda r: r[0], reverse=True):
                out.writerow(
                    [
                        date.isoformat(),
                        item.get(FIELDS[0], ""),
                        item.get(FIELDS[1], ""),
                        amount(item.get(FIELDS[2], ""), st, f"{date} Net"),
                        amount(item.get(FIELDS[3], ""), st, f"{date} Gross"),
                    ]
                )

    for warning in st.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    if fatal:
        print(f"ERROR: {fatal}", file=sys.stderr)
        sys.exit(2)
    sys.exit(1 if st.warnings else 0)


if __name__ == "__main__":
    main()
