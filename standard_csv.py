"""Read and write the standard transaction CSV (docs/standard_csv_format.md)."""

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

REVISION = "txn-1"
NA = "-"  # the converter cannot supply this column


class StandardCsvError(ValueError):
    pass


class Field(NamedTuple):
    name: str
    required: bool = False
    type: str = "str"


def _fields(names, required=False, type="str"):
    return [Field(n, required, type) for n in names.split()]


# Column order is part of the revision: any change here needs a new REVISION.
FIELDS = tuple(
    _fields("revision", True)
    + _fields("transaction_date", type="date")
    + _fields("date", True, "date")
    + _fields("time")
    + _fields("statement_date", type="date")
    + _fields("source account_type account_ref", True)
    + _fields("seq", True, "int")
    + _fields("kind description", True)
    + _fields("amount", True, "decimal")
    + _fields("currency", True)
    + _fields("sort_code card_holder type")
    + _fields("balance", type="decimal")
    + _fields("location counterparty external_id group_id source_file")
    + _fields("source_line", type="int")
    + _fields("original_amount", type="decimal")
    + _fields("original_currency")
    + _fields("fx_rate fx_fee", type="decimal")
    + _fields("ticker isin instrument_name")
    + _fields("quantity price", type="decimal")
    + _fields("price_currency")
    + _fields("fees withholding_tax value_gbp", type="decimal")
    + _fields("settlement_date", type="date")
    + _fields("reference merchant_category country recurring status wallet tx_hash")
)

KINDS = frozenset(
    "payment refund deposit withdrawal transfer interest dividend fee buy sell "
    "free_shares corporate_action other".split()
)

# When adding a revision, keep the old one here as a frozen tuple of Fields.
REVISIONS = {REVISION: FIELDS}

_PARSERS = {"str": str, "int": int, "decimal": Decimal, "date": date.fromisoformat}


def _parse(field, text):
    try:
        value = _PARSERS[field.type](text)
        if field.type == "decimal" and not value.is_finite():
            raise ValueError
    except (ValueError, InvalidOperation):
        raise StandardCsvError(f"{field.name}: bad {field.type} {text!r}") from None
    if field.name == "kind" and value not in KINDS:
        raise StandardCsvError(f"kind: unknown value {text!r}")
    return value


def _format(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def write(path, rows, supported):
    """Write rows (dicts, oldest first). `supported` names the optional columns
    this converter can supply. Nothing is written if any row is invalid."""
    names = [f.name for f in FIELDS]
    optional = {f.name for f in FIELDS if not f.required}
    supported = set(supported)
    if supported - optional:
        raise StandardCsvError(f"not optional columns: {sorted(supported - optional)}")

    output = []
    for seq, row in enumerate(rows, start=1):
        automatic = {"revision", "seq"}
        unexpected = set(row) - (set(names) - automatic)
        if unexpected:
            raise StandardCsvError(f"row {seq}: unexpected keys {sorted(unexpected)}")
        row = dict(row, revision=REVISION, seq=seq)
        line = []
        for field in FIELDS:
            text = _format(row.get(field.name))
            if field.required:
                if text in ("", NA):
                    raise StandardCsvError(
                        f"row {seq}: required column {field.name!r} not supplied")
            elif field.name not in supported:
                if text not in ("", NA):
                    raise StandardCsvError(
                        f"row {seq}: {field.name!r} has a value but is not supported")
                text = NA
            elif text == NA:
                raise StandardCsvError(
                    f"row {seq}: {field.name!r} is supported, so cannot be {NA!r}")
            if text:
                if text != NA:
                    _parse(field, text)
            line.append(text)
        output.append(line)

    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(names)
        writer.writerows(output)


class Record(dict):
    """One row. Blank and '-' both read as None; `unsupported` tells them apart."""

    unsupported = frozenset()


def read(path):
    """Return the file's rows as Records with typed values."""
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle, strict=True)
        header = next(reader, [])
        known = {r: f for r, f in REVISIONS.items() if header == [x.name for x in f]}
        if not known:
            raise StandardCsvError(f"{path}: header matches no known revision")

        records, revision, unsupported = [], None, None
        for line in reader:
            where = f"{path} line {reader.line_num}"
            if len(line) != len(header):
                raise StandardCsvError(f"{where}: wrong number of columns")
            revision = revision or line[0]
            if line[0] != revision or revision not in known:
                raise StandardCsvError(f"{where}: unknown or mixed revision {line[0]!r}")
            record = Record()
            for field, text in zip(known[revision], line):
                if text in ("", NA):
                    if field.required:
                        raise StandardCsvError(f"{where}: {field.name} is required")
                    record[field.name] = None
                else:
                    try:
                        record[field.name] = _parse(field, text)
                    except StandardCsvError as exc:
                        raise StandardCsvError(f"{where}: {exc}") from None
            record.unsupported = frozenset(n for n, t in zip(header, line) if t == NA)
            if unsupported is None:
                unsupported = record.unsupported
            elif record.unsupported != unsupported:
                raise StandardCsvError(f"{where}: '-' columns differ between rows")
            records.append(record)
        return records
