"""Temporary loader: Lloyds data in the standard transaction CSV.

Returns what load_statement_lloyds returns for the export it was converted from.
"""

from datetime import datetime, time
from decimal import Decimal

import standard_csv
from flow_analyser.core.types import Transaction
from flow_analyser.core.utils import print_pass, print_warning
from flow_analyser.loaders.lloyds import KNOWN_TRANSACTION_TYPES


def load_statement_lloyds_universal(filename, verbose, stats, control=None, statement_type=None):
    print_pass(f"Analysing statment {filename}", verbose, stats)
    records = standard_csv.read(filename)

    transactions = []
    unknown_types = set()

    # The file is oldest first; flow expects newest first, like the Lloyds export.
    # Numbering from 2 then gives each row its line number in that export.
    for line_number, record in enumerate(reversed(records), start=2):
        if record["source"] != "lloyds-csv":
            raise RuntimeError(f"{filename}: not converted from a Lloyds export")

        amount = record["amount"]
        transaction_type = record["type"] or ""
        if transaction_type not in KNOWN_TRANSACTION_TYPES:
            unknown_types.add(transaction_type)

        transactions.append(
            Transaction(
                line_number=line_number,
                date=datetime.combine(record["date"], time()),
                transaction_type=transaction_type,
                description=record["description"],
                debit=-amount if amount < 0 else Decimal("0"),
                credit=amount if amount > 0 else Decimal("0"),
                balance=record["balance"],
                sort_code=record["sort_code"],
                account_number=record["account_ref"],
            )
        )

    for transaction_type in sorted(unknown_types):
        print_warning(f"unknown transaction type '{transaction_type}'", stats)

    return transactions
