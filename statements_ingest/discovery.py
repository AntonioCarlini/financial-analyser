"""Finding statement files. Deliberately separate so layouts can change.

A discoverer has two methods:

    classify(path) -> (SourceFile, None) or (None, reason)
        Judge ONE file by its name. Used directly when the data file names the
        files explicitly (a file that does not classify is then an error).
    discover(directory) -> (files, ignored)
        Judge every file in a directory (what the single-directory command uses).
        Built on classify(), so the two always agree.

To support a new naming scheme or folder layout, add a subclass of Discoverer,
implement classify() (and sort_key() if order matters) and point the
provider's `discoverer` attribute at it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .models import normalise_account_type


@dataclass(frozen=True)
class SourceFile:
    path: Path
    source_type: str
    # Optional hints, cross-checked against the document's contents when present.
    account_type: str | None = None
    year: int | None = None
    month: int | None = None


def _candidates(directory: Path):
    for path in sorted(Path(directory).iterdir()):
        if path.is_file() and not path.name.startswith("."):
            yield path


class Discoverer:
    """Base class: subclasses implement classify(); discover() comes for free."""

    def classify(self, path: Path):
        raise NotImplementedError

    def sort_key(self, sf: SourceFile):
        return sf.path.parts

    def discover(self, directory: Path):
        files, ignored = [], []
        for path in _candidates(directory):
            sf, reason = self.classify(path)
            if sf is not None:
                files.append(sf)
            else:
                ignored.append((path, reason))
        files.sort(key=self.sort_key)
        return files, ignored


class MonthlyFilenameDiscoverer(Discoverer):
    """Single directory of files named like GIA-Statement-2026-10.pdf."""

    PATTERN = re.compile(
        r"^(?P<type>[A-Za-z]+)-Statement-(?P<year>\d{4})-(?P<month>\d{2})\.pdf$", re.I
    )

    def classify(self, path: Path):
        m = self.PATTERN.match(path.name)
        if not m:
            return None, "filename does not match <TYPE>-Statement-YYYY-MM.pdf"
        account_type = normalise_account_type(m["type"])
        month = int(m["month"])
        if account_type is None:
            return None, f"unrecognised account type {m['type']!r}"
        if not 1 <= month <= 12:
            return None, f"invalid month {m['month']!r}"
        return SourceFile(path, "statement", account_type, int(m["year"]), month), None

    def sort_key(self, sf: SourceFile):
        return (sf.year, sf.month, sf.account_type)


class ActivityStatementDiscoverer(Discoverer):
    """Files named like Activity-Statement-2025-04-06-2026-04-05.pdf.

    Dates are read from inside the document, so the name only has to start
    with Activity-Statement.
    """

    PATTERN = re.compile(r"^Activity-Statement.*\.pdf$", re.I)

    def classify(self, path: Path):
        if self.PATTERN.match(path.name):
            return SourceFile(path, "activity_statement"), None
        return None, "filename does not match Activity-Statement*.pdf"


class CsvFileDiscoverer(Discoverer):
    """Any .csv file in the directory. The adapter decides from the contents whether it is
    a report it understands (a CSV of the wrong kind is rejected with a clear message)."""

    PATTERN = re.compile(r".+\.csv$", re.I)

    def classify(self, path: Path):
        if self.PATTERN.match(path.name):
            return SourceFile(path, "csv_report"), None
        return None, "not a .csv file"

class ContractNoteDiscoverer(Discoverer):
    """Files named like 2022-10-21-Contract-Note.pdf (or ...-Contract-Note-1.pdf for a second one
    on the same day). Everything else, including a hand-renamed original, is ignored by name;
    the adapter decides from the contents whether a file is a contract note."""

    PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}-Contract-Note(?:-\d+)?\.pdf$", re.I)

    def classify(self, path: Path):
        if self.PATTERN.match(path.name):
            return SourceFile(path, "contract_note"), None
        return None, "filename does not match YYYY-MM-DD-Contract-Note[-N].pdf"

    def sort_key(self, sf: SourceFile):
        return sf.path.name      # the date leads the name, so this is date order

