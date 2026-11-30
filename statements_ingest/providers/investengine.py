"""Adapter for InvestEngine 'Cash Statement' CSV reports.

One file holds one section per portfolio, each starting with a line such as
    Cash Statement: 06 Apr 2021 - 28 Nov 2026 (Portfolio: NAME / Reference: IP00000000)
followed by the headings Date,Activity,Credit,Debit,Balance and one row per cash movement.
Each portfolio becomes one account, identified by its reference.

What each portfolio contributes:
    snapshot       closing cash balance at the end of the range (no holdings: the cash
                   statement does not value them)
    period total   the reported opening balance
    transactions   deposits, transfers between your own portfolios, purchases and sales

Conventions:
    * The report does not say whether a portfolio is a GIA, ISA or pension: supply
      --account-type on the command line.
    * Amounts are signed from the portfolio's point of view (credit +, debit -), in GBP.
    * 'Transfer in/out' moves cash between your own portfolios: kind 'transfer', with the
      other portfolio's reference in `counterparty`. These are not deposits or withdrawals.
    * Dates have no time of day: transactions are stamped 00:00:00 UTC, and a date range is
      stored as the whole of its first and last day (UTC).
    * Every row's running balance is checked, and a portfolio that does not add up is rejected.
    * 'Purchase of' is the wording seen so far. 'Sale of' is assumed to mirror it. Any other
      wording (dividends, fees, ...) is rejected by name until it is added here.
"""
from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..discovery import CsvFileDiscoverer
from ..models import (ParsedAccount, ParsedDocument, ParseProblem, PeriodTotal,
                      Transaction, masked)

HEADER_RE = re.compile(
    r"^Cash Statement:\s*(?P<start>\d{1,2} [A-Za-z]{3} \d{4})\s*-\s*(?P<end>\d{1,2} [A-Za-z]{3} \d{4})"
    r"\s*\(Portfolio:\s*(?P<name>.*?)\s*/\s*Reference:\s*(?P<ref>[A-Za-z0-9]+)\s*\)\s*$")
HEADINGS = ["date", "activity", "credit", "debit", "balance"]
NUM = r"\d[\d,]*(?:\.\d+)?"

PAYMENT_RE = re.compile(r"^Payment Received$", re.I)
TRANSFER_OUT_RE = re.compile(r"^Transfer out to portfolio (?P<ref>\S+)$", re.I)
TRANSFER_IN_RE = re.compile(r"^Transfer in from portfolio (?P<ref>\S+)$", re.I)
TRADE_RE = re.compile(
    rf"^(?P<verb>Purchase|Sale) of (?P<qty>{NUM}) (?P<name>.+?) @ (?P<price>{NUM})\.\s*"
    r"External Ref\s*=\s*(?P<ref>\S+)$", re.I)


def digits_masked(text: str) -> str:
    return re.sub(r"\d", "9", text)


def fields(line: str) -> list[str]:
    return [c.strip() for c in next(csv.reader([line]))]


def number(s: str):
    s = s.strip().replace(",", "")
    if s == "":
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        raise ParseProblem(f"unrecognised number {masked(s)!r}")


def need(condition: bool, row: int, what: str) -> None:
    if not condition:
        raise ParseProblem(f"row {row}: {what}")


def transaction(day, activity: str, credit, debit, n: int, acct: ParsedAccount) -> Transaction:
    ts = f"{day:%Y-%m-%d}T00:00:00Z"
    amount = (credit or Decimal(0)) - (debit or Decimal(0))
    common = {"timestamp": ts, "amount": amount, "currency": "GBP"}

    if PAYMENT_RE.match(activity):
        need(credit is not None, n, "a payment received must be a credit")
        return Transaction(kind="deposit", raw_type="Payment Received", **common)

    m = TRANSFER_OUT_RE.match(activity)
    if m:
        need(debit is not None, n, "a transfer out must be a debit")
        return Transaction(kind="transfer", raw_type="Transfer out", counterparty=m["ref"], **common)
    m = TRANSFER_IN_RE.match(activity)
    if m:
        need(credit is not None, n, "a transfer in must be a credit")
        return Transaction(kind="transfer", raw_type="Transfer in", counterparty=m["ref"], **common)

    m = TRADE_RE.match(activity)
    if m:
        buy = m["verb"].lower() == "purchase"
        need((debit is not None) if buy else (credit is not None), n,
             "a purchase must be a debit and a sale a credit")
        qty, price = Decimal(m["qty"].replace(",", "")), Decimal(m["price"].replace(",", ""))
        # Is the price in pounds or pence? Settle it from the arithmetic, never by assumption.
        gross, expected = qty * price, abs(amount)
        tol = max(Decimal("0.05"), expected * Decimal("0.005"))
        if abs(gross - expected) <= tol:
            price_ccy = "GBP"
        elif abs(gross / 100 - expected) <= tol:
            price_ccy = "GBX"
        else:
            price_ccy = ""
            acct.notes.append(f"row {n}: quantity x price does not match the amount")
        return Transaction(
            kind="buy" if buy else "sell", raw_type=m["verb"].capitalize(),
            instrument_name=m["name"].strip(), quantity=qty if buy else -qty,
            price=price, price_currency=price_ccy, external_id=m["ref"], **common)

    raise ParseProblem(
        f"row {n}: unrecognised activity {digits_masked(activity)!r}: "
        "add it to providers/investengine.py")


def fill(acct: ParsedAccount, start, end, body: list[str]) -> None:
    if not body or [c.lower() for c in fields(body[0])] != HEADINGS:
        raise ParseProblem("expected the headings Date,Activity,Credit,Debit,Balance under the section title")
    running = None
    for n, line in enumerate(body[1:], start=1):
        f = fields(line)
        need(len(f) == 5, n, f"expected 5 columns, found {len(f)}")
        date_s, activity, credit_s, debit_s, balance_s = f
        try:
            day = datetime.strptime(date_s, "%d/%m/%y").date()
        except ValueError:
            raise ParseProblem(f"row {n}: unrecognised date {masked(date_s)!r}")
        credit, debit, balance = number(credit_s), number(debit_s), number(balance_s)
        need(balance is not None, n, "no balance")
        need(start <= day <= end, n, "date outside the statement's range")

        if activity.lower() == "opening balance":
            need(n == 1, n, "an opening balance must be the first row")
            need(credit is None and debit is None, n, "an opening balance has no credit or debit")
            running = balance
            acct.totals.append(PeriodTotal("opening_balance", balance, "GBP"))
            continue
        need(running is not None, n, "the first row must be the opening balance")
        need((credit is None) != (debit is None), n, "needs exactly one of credit and debit")
        running += (credit or Decimal(0)) - (debit or Decimal(0))
        need(running == balance, n, f"running balance does not match the statement ({day})")
        acct.transactions.append(transaction(day, activity, credit, debit, n, acct))
    if running is None:
        raise ParseProblem("no rows under the headings")
    acct.cash = running


def check_transfers(accounts: list[ParsedAccount]) -> None:
    """Each transfer out should have a matching transfer in on the same day. Only portfolios
    that appear in this file can be checked."""
    by_ref = {a.account_ref: a for a in accounts}
    outs, ins = Counter(), Counter()
    for a in accounts:
        for t in a.transactions:
            if t.kind == "transfer" and t.amount < 0:
                outs[(a.account_ref, t.counterparty, t.timestamp, -t.amount)] += 1
            elif t.kind == "transfer":
                ins[(t.counterparty, a.account_ref, t.timestamp, t.amount)] += 1
    for (src, dst, ts, _), _n in (outs - ins).items():
        if dst in by_ref:
            by_ref[src].notes.append(f"transfer out to {dst} on {ts[:10]} has no matching transfer in")
    for (src, dst, ts, _), _n in (ins - outs).items():
        if src in by_ref:
            by_ref[dst].notes.append(f"transfer in from {src} on {ts[:10]} has no matching transfer out")


class InvestEngineParser:
    name = "investengine"
    version = "1"
    coverage = "ranges"
    needs_account_type = True
    portfolios_per_account = True   # one file holds several portfolios (pots) of one account
    discoverer = CsvFileDiscoverer()

    def read(self, path: Path) -> ParsedDocument:
        return self.parse_text(self.extract_text(path))

    @staticmethod
    def extract_text(path: Path) -> str:
        return Path(path).read_text(encoding="utf-8-sig")   # the report starts with a byte-order mark

    @staticmethod
    def parse_text(text: str) -> ParsedDocument:
        doc = ParsedDocument(source_type="cash_statement")
        lines = [ln.strip() for ln in text.replace("\ufeff", "").splitlines()]
        sections, current = [], None
        for ln in (ln for ln in lines if ln):
            m = HEADER_RE.match(ln)
            if m:
                current = (m, [])
                sections.append(current)
            elif ln.lower().startswith("cash statement"):
                # Looks like a section title but isn't one we understand: never drop it silently.
                doc.warnings.append(f"unrecognised section title: {digits_masked(ln)!r}")
                current = None
            elif current is not None:
                current[1].append(ln)
        if not sections:
            doc.warnings.append("no 'Cash Statement:' sections found: not an InvestEngine cash statement")
            return doc

        seen = set()
        for m, body in sections:
            try:
                start = datetime.strptime(m["start"], "%d %b %Y").date()
                end = datetime.strptime(m["end"], "%d %b %Y").date()
            except ValueError:
                doc.warnings.append("a section title has an unrecognised date")
                continue
            acct = ParsedAccount(
                account_ref=m["ref"], label=m["name"].strip(), currency="GBP",
                period_start=f"{start:%Y-%m-%d}T00:00:00Z", period_end=f"{end:%Y-%m-%d}T23:59:59Z")
            acct.as_of = acct.period_end
            if m["ref"] in seen:
                acct.warnings.append("this portfolio appears twice in the file")
            seen.add(m["ref"])
            try:
                fill(acct, start, end, body)
            except ParseProblem as e:
                acct.warnings.append(str(e))
            doc.accounts.append(acct)
        check_transfers([a for a in doc.accounts if not a.warnings])
        return doc
