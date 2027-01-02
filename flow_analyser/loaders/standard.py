"""Loader for the standard transaction CSV (docs/standard_csv_format.md).

Every source should use this. Raw downloads are converted first:
scripts/prepare-flow-inputs.py does that for a data file.
"""

from datetime import datetime, time
from decimal import Decimal

import standard_csv
from flow_analyser.core.control import get_cardholder_mapping
from flow_analyser.core.types import Transaction
from flow_analyser.core.utils import print_pass, print_warning


def load_statement_standard(filename, verbose, stats, control=None, statement_type=None):
    print_pass(f"Analysing statement {filename}", verbose, stats)
    mapping = get_cardholder_mapping(statement_type, control) if control else {}

    transactions = []
    unknown_card_members = set()

    records = standard_csv.read(filename)
    for record in records:
        amount = record["amount"]

        member = record["card_holder"]
        card_holder = mapping.get(member)
        if member and card_holder is None:
            unknown_card_members.add(member)

        balance = record["balance"]

        transactions.append(
            Transaction(
                line_number=record["source_line"] or record["seq"],
                date=datetime.combine(record["date"], time()),
                transaction_type=record["type"] or "",
                description=record["description"],
                debit=-amount if amount < 0 else Decimal("0"),
                credit=amount if amount > 0 else Decimal("0"),
                balance=Decimal("0") if balance is None else balance,
                sort_code=record["sort_code"] or "",
                account_number=record["account_ref"],
                card_holder=card_holder,
            )
        )

    for member in sorted(unknown_card_members):
        print_warning(f"Unknown card member '{member}' on statement {filename}", stats)

    # Back into the order of the original download. Capital One statements are
    # numbered oldest first but have always been handed on newest first, so
    # that one is reversed to leave report listings as they were. NatWest is
    # numbered newest first, and is handed on that way, like Lloyds.
    newest_first = any(r["source"] == "capitalone-pdf" for r in records)
    return sorted(transactions, key=lambda t: t.line_number, reverse=newest_first)
