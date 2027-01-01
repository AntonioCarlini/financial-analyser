
"""Lloyds loader. Reads the standard transaction CSV, not the raw bank export:
convert that first (scripts/prepare-flow-inputs.py does it for a data file).
"""

from datetime import datetime, time
from decimal import Decimal

import standard_csv

from flow_analyser.core.types import Transaction
from flow_analyser.core.utils import (
    print_pass,
    print_warning,
)


# BGC  - Bank Giro Credit: electronic deposit
# CHQ  - Payment to someone else by cheque
# COR  - Correction by bank
# CPT  - Cashpoint withdrawl
# CSH  - Cash payment into account
# DD   - Direct debit payment (out)
# DEB  -
# DEP  - Deposit of cheque
# FPI  - Fast Payment in
# FPO  - Fast Payment out
# SO   - Standing order
# TFR  - ???

KNOWN_TRANSACTION_TYPES = {
    "BGC",
    "CHQ",
    "COR",
    "CPT",
    "CSH",
    "DD",
    "DEB",
    "DEP",
    "FPI",
    "FPO",
    "SO",
    "TFR",
}

TRANSACTION_RULES = {
    "BGC": {"credit_only": True},
    "CHQ": {"debit_only": True},
    "COR": {},
    "CPT": {"debit_only": True},
    "CSH": {"credit_only": True},
    "DD":  {"debit_only": True},
    "DEB": {"debit_only": True},
    "DEP": {"credit_only": True},
    "FPI": {"credit_only": True},
    "FPO": {"debit_only": True},
    "SO":  {"debit_only": True},
    "TFR": {},
}

def load_statement_lloyds(filename, verbose, stats, control=None, statement_type=None):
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

def validate_transaction_types(
    transactions,
    verbose,
    stats,
):
    seen_types = set()

    for tx in transactions:

        tx_type = tx.transaction_type

        seen_types.add(tx_type)

        if tx_type not in TRANSACTION_RULES:
            print_warning(
                f"unknown transaction type "
                f"'{tx_type}' "
                f"on line {tx.line_number}",
                stats,
            )
            continue

        rules = TRANSACTION_RULES[tx_type]

        if rules.get("credit_only"):

            if tx.debit != 0:
                print_warning(
                    f"line {tx.line_number}: "
                    f"{tx_type} expected money in "
                    f"but debit amount is "
                    f"£{tx.debit:,.2f}",
                    stats,
                )

        if rules.get("debit_only"):

            if tx.credit != 0:
                print_warning(
                    f"line {tx.line_number}: "
                    f"{tx_type} expected money out "
                    f"but credit amount is "
                    f"£{tx.credit:,.2f}",
                    stats,
                )

    print_pass(
        f"{len(seen_types)} transaction types analysed",
        verbose,
        stats,
    )
