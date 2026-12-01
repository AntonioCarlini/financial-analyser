"""Adapter for Scottish Widows 'Contract note' PDFs (Group Personal Pension).

One note is one page and looks like this (fixed wording; letters/digits vary):

    Contract note for <FULLNAMEINCAPS>
    Membership number: <reference>
    <scheme name>
    The following buy transaction(s) for your Group Personal Pension were completed on <date>.
    <column headings over three lines>
    <Order ID> <fund name> <ISIN> <date> <time order placed> <transaction time> <units> <price> £<charges> £<amount>
    The following sell transaction(s) for your Group Personal Pension were completed on <date>.
    <column headings over three lines>
    <row>
    Please note:
    'Date and time order placed' represents ...
    'Transaction Time' represents ...

Either section may be absent and each may hold several rows. A note with neither (seen once:
the title, the Membership number, the scheme name and the 'Please note:' text only) is
accepted and has no transactions; the CLI reports it as EMPTY and stores nothing.

What a note contributes: transactions only (no snapshot, no positions, no period totals).

Conventions:
    * account_type is PENSION; account_ref is the Membership number. The scheme name is
      read into `ParsedAccount.scheme` so the caller can check it; it is not stored.
    * The name on the note is required to be present but is never kept.
    * timestamp = the note's completion date + the Transaction time, taken as UK local time
      and stored as UTC. The order-placed time is checked but not kept.
    * quantity is signed (sell negative); amount is signed from the account's view
      (buy negative, sell positive) and is the printed 'Amount', `fees` the printed 'Charges'.
    * external_id is the Order ID.

Strict by design: anything unexpected is a hard problem (the file is rejected), so that real
notes show what needs relaxing. Messages never quote the note: lines are masked.
Soft notes: ISIN check digit; units x price against the amount (buy: amount invested after
charges, assumed to equal units x price; sell: amount raised after charges, assumed to equal
units x price less charges; price in pounds or pence settled by arithmetic).

Pages: extract_text joins pages with a PAGE_BREAK line (a visible marker survives any
re-flowing of the text, a form feed does not), so parse_text stays pure. Exactly one page
must start with 'Contract note for'. A long note runs onto following pages (with four rows the
'Please note:' text moves to page 2): pages after the first are read as part of the note until
the whole 'Please note:' text has been seen. Pages outside the note (a covering letter before
it, a footnote page) are ignored and reported as a soft note, unless one of them holds a
buy/sell sentence or a transaction row, in which case the file is rejected rather than
silently dropping data.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from ..discovery import ContractNoteDiscoverer
from ..models import ParsedAccount, ParsedDocument, ParseProblem, Transaction, masked

LONDON = ZoneInfo("Europe/London")
NUM = r"\d[\d,]*(?:\.\d+)?"

TITLE_RE = re.compile(r"^Contract note for \S.*$")
MEMBERSHIP_RE = re.compile(r"^Membership number:\s*(?P<ref>[A-Za-z0-9]+)$")
SECTION_RE = re.compile(
    r"^The following (?P<kind>buy|sell) transaction\(s\) for your Group Personal Pension "
    r"were completed on (?P<date>\d{1,2} [A-Za-z]+ \d{4})\.$")
ROW_RE = re.compile(
    r"^(?P<order>\d+) (?P<name>.+?) (?P<isin>[A-Z]{2}[A-Z0-9]{9}\d) "
    r"(?P<placed>\d{1,2} [A-Za-z]{3} \d{4}) (?P<ptime>\d{2}:\d{2}) (?P<ttime>\d{2}:\d{2}) "
    rf"(?P<units>{NUM}) (?P<price>{NUM}) £(?P<charges>{NUM}) £(?P<amount>{NUM})$")

PLEASE_NOTE = "Please note:"
PAGE_BREAK = "--- page break ---"
STRAY_RE = re.compile(r"^The following (?:buy|sell) transaction")
EXPECTED_TAIL = " ".join((
    PLEASE_NOTE,
    "'Date and time order placed' represents when your trade is submitted by "
    "Scottish Widows to the Fund Manager.",
    "'Transaction Time' represents the time on the date the transaction took place when "
    "your trade details are received back from the Fund Manager.",
))

# The three physical heading lines are compared as a bag of words, not in order: how the
# extractor interleaves them is not something the layout guarantees. Wording changes and
# added or missing columns are still caught.
HEADINGS = {
    "buy": Counter("Order ID Investment ISIN Date and time order placed Transaction time "
                   "Number of units / shares Price Charges Amount invested after charges".split()),
    "sell": Counter("Order ID Investment ISIN Date and time order placed Transaction time "
                    "Number of units / shares Price Charges Amount raised after charges".split()),
}


def normalise(line: str) -> str:
    line = line.replace("\u2018", "'").replace("\u2019", "'").replace("\u00a0", " ")
    return " ".join(line.split())


def need(condition: bool, what: str) -> None:
    if not condition:
        raise ParseProblem(what)


def split_pages(text: str) -> list[list[str]]:
    """Normalised, non-blank lines of each page. Pages are separated by PAGE_BREAK lines."""
    pages, current = [], []
    for ln in (normalise(x) for x in text.splitlines()):
        if ln == PAGE_BREAK:
            pages.append(current)
            current = []
        elif ln:
            current.append(ln)
    pages.append(current)
    return pages


def tail_complete(lines: list[str]) -> bool:
    """True once the whole 'Please note:' text (and anything after it) has been seen."""
    if PLEASE_NOTE not in lines:
        return False
    return " ".join(lines[lines.index(PLEASE_NOTE):]).startswith(EXPECTED_TAIL)


def dec(s: str) -> Decimal:
    return Decimal(s.replace(",", ""))


def isin_ok(isin: str) -> bool:
    """ISIN check digit: letters become two digits (A=10 ... Z=35), then the Luhn test."""
    digits = "".join(str(int(c, 36)) for c in isin)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def long_date(text: str):
    try:
        return datetime.strptime(text, "%d %B %Y").date()
    except ValueError:
        raise ParseProblem(f"unrecognised date in a section sentence: {masked(text)!r}")


def make_transaction(kind: str, day, n: int, line: str, acct: ParsedAccount) -> Transaction:
    m = ROW_RE.match(line)
    need(m is not None, f"{kind} row {n}: unrecognised line {masked(line)!r}")
    try:
        placed = datetime.strptime(m["placed"], "%d %b %Y").date()
        ptime = datetime.strptime(m["ptime"], "%H:%M").time()
        ttime = datetime.strptime(m["ttime"], "%H:%M").time()
    except ValueError:
        raise ParseProblem(f"{kind} row {n}: unrecognised date or time {masked(line)!r}")
    need(placed == day, f"{kind} row {n}: the order was placed on a different date from the "
                        "one the section says it completed")

    units, price, charges, amount = (dec(m[k]) for k in ("units", "price", "charges", "amount"))
    local = datetime.combine(day, time(ttime.hour, ttime.minute), tzinfo=LONDON)
    timestamp = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if not isin_ok(m["isin"]):
        acct.notes.append(f"{kind} row {n}: the ISIN check digit is wrong")
    gross = units * price
    expected = amount if kind == "buy" else amount + charges
    tol = max(Decimal("0.05"), expected * Decimal("0.001"))
    if abs(gross - expected) <= tol:
        price_ccy = "GBP"
    elif abs(gross / 100 - expected) <= tol:
        price_ccy = "GBX"
    else:
        price_ccy = ""
        acct.notes.append(f"{kind} row {n}: units x price does not match the amount")

    buy = kind == "buy"
    return Transaction(
        timestamp=timestamp, kind=kind, raw_type=kind.capitalize(), isin=m["isin"],
        instrument_name=m["name"].strip(), quantity=units if buy else -units,
        price=price, price_currency=price_ccy, amount=-amount if buy else amount,
        currency="GBP", fees=charges, external_id=m["order"])


def read_section(lines: list[str], pos: int, kind: str, day, acct: ParsedAccount):
    """Read the column headings, then rows up to the next section or 'Please note:'."""
    expected, seen = HEADINGS[kind], Counter()
    while seen != expected:
        need(pos < len(lines), f"{kind} section: the column headings are incomplete")
        seen += Counter(lines[pos].split())
        need(all(seen[w] <= expected[w] for w in seen),
             f"{kind} section: unexpected text in the column headings: {masked(lines[pos])!r}")
        pos += 1
    rows = []
    while pos < len(lines) and lines[pos] != PLEASE_NOTE and not lines[pos].startswith("The following"):
        rows.append(make_transaction(kind, day, len(rows) + 1, lines[pos], acct))
        pos += 1
    need(rows, f"{kind} section: no rows under the column headings")
    return pos, rows


def fill(acct: ParsedAccount, lines: list[str]) -> None:
    need(len(lines) > 1, "nothing after the title")
    m = MEMBERSHIP_RE.match(lines[1])
    need(m is not None, "expected 'Membership number:' on the line after the title")
    acct.account_ref = m["ref"]
    need(len(lines) > 2 and not lines[2].startswith(("The following", PLEASE_NOTE)),
         "no scheme name line after the Membership number")
    acct.scheme = lines[2]

    pos, sections = 3, {}
    while pos < len(lines) and lines[pos] != PLEASE_NOTE:
        m = SECTION_RE.match(lines[pos])
        need(m is not None, f"unrecognised line where a buy or sell section should start: "
                            f"{masked(lines[pos])!r}")
        kind = m["kind"]
        need(kind not in sections, f"two {kind} sections")
        day = long_date(m["date"])
        pos, rows = read_section(lines, pos + 1, kind, day, acct)
        sections[kind] = (day, rows)
    need(len({day for day, _ in sections.values()}) <= 1, "the buy and sell sections are dated differently")
    need(pos < len(lines), "the 'Please note:' text is missing")
    rest = " ".join(lines[pos:])
    need(rest.startswith(EXPECTED_TAIL), "the text from 'Please note:' on is not the expected wording")
    extra = rest[len(EXPECTED_TAIL):].strip()
    need(not extra, f"unexpected text after the 'Please note:' wording: {masked(extra)[:80]!r}")

    for _, rows in sections.values():
        acct.transactions.extend(rows)
    ids = Counter(t.external_id for t in acct.transactions)
    for order_id in sorted(i for i, c in ids.items() if c > 1):
        acct.notes.append(f"order ID {masked(order_id)} appears more than once")


class ScottishWidowsContractNoteParser:
    name = "scottishwidows"       # stored in every row: never rename
    version = "3"
    coverage = "events"           # notes are events: no gap report is possible
    needs_account_type = False    # the sentences say 'Group Personal Pension'
    discoverer = ContractNoteDiscoverer()

    def read(self, path: Path) -> ParsedDocument:
        return self.parse_text(self.extract_text(path))

    @staticmethod
    def extract_text(path: Path) -> str:
        import pdfplumber                       # imported here so the tests do not need it
        with pdfplumber.open(path) as pdf:
            return ("\n" + PAGE_BREAK + "\n").join((page.extract_text() or "") for page in pdf.pages)

    @staticmethod
    def parse_text(text: str) -> ParsedDocument:
        doc = ParsedDocument(source_type="contract_note")
        pages = split_pages(text)
        note_pages = [i for i, p in enumerate(pages) if p and TITLE_RE.match(p[0])]
        if not note_pages:
            doc.warnings.append("not a Scottish Widows contract note: no page starts with "
                                "'Contract note for'")
            return doc
        if len(note_pages) > 1:
            doc.warnings.append(f"{len(note_pages)} pages start a contract note; expected one")
            return doc
        first = last = note_pages[0]
        lines = list(pages[first])
        while not tail_complete(lines) and last + 1 < len(pages):
            last += 1                       # the note runs on: read the next page as part of it
            lines += pages[last]
        others = [p for i, p in enumerate(pages) if not first <= i <= last]
        if any(STRAY_RE.match(ln) or ROW_RE.match(ln) for p in others for ln in p):
            doc.warnings.append("a page outside the contract note holds buy or sell transactions")
            return doc
        acct = ParsedAccount(account_type="PENSION", currency="GBP")
        doc.accounts.append(acct)
        if others:
            acct.notes.append(f"{len(others)} other page(s) ignored: no contract-note content")
        try:
            fill(acct, lines)
        except ParseProblem as e:
            acct.warnings.append(str(e))
        return doc
