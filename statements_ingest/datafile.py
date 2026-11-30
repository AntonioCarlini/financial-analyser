"""Load and validate the ingester's YAML data file.

The data file says where the statements are and what they are:

    store: ../finance-data/store
    store_prefix: AB                      # optional (see below)
    people:
      AB:
        accounts:
          - name: Freetrade GIA
            account_type: GIA
            account_ref: ACC-123          # optional
            opened: 2023-06-01            # optional
            closed: 2025-01-31            # optional
            scheme_name: Pension Scheme   # optional; pensions only
            sources:
              - type: freetrade-statement
                files: freetrade/GIA-Statement-*.pdf

This module only reads and checks the file and expands the globs. It parses
no statements and touches no store, so it can be tested with plain text files.

Design rules
- Everything is validated up front and ALL problems are reported together,
  so one run fixes a whole file rather than one error at a time.
- Unknown keys and unknown document types are rejected by name.
- A glob that matches nothing is an error.
- A file matched by two sources is an error (it would be ingested twice).
- Paths (`store`, `files`) are relative to the data file, not the current
  directory. A leading `~` is expanded; absolute paths are allowed.
- Messages name keys, accounts and patterns, never statement contents.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Collection

import yaml


class DataFileError(Exception):
    """The data file is unusable. `problems` lists every issue found."""

    def __init__(self, path: Path | str, problems: list[str]):
        self.path = str(path)
        self.problems = list(problems)
        super().__init__(
            f"{self.path}: {len(self.problems)} problem(s)\n"
            + "\n".join(f"  - {p}" for p in self.problems)
        )


@dataclass(frozen=True)
class SourceSpec:
    doc_type: str               # a document-type name, e.g. "freetrade-statement"
    patterns: tuple[str, ...]   # the glob(s) as written in the file
    files: tuple[Path, ...]     # expanded, de-duplicated, sorted, files only


@dataclass(frozen=True)
class AccountSpec:
    person: str
    name: str
    account_type: str           # normalised (SIPP -> PENSION)
    account_ref: str | None
    opened: date | None
    closed: date | None
    sources: tuple[SourceSpec, ...]
    scheme_name: str | None = None

@dataclass(frozen=True)
class DataFile:
    path: Path
    store_dir: Path
    store_prefix: str
    accounts: tuple[AccountSpec, ...]


# --------------------------------------------------------------------------
# Strict YAML reading: a repeated key is an error, not "last one wins".
# --------------------------------------------------------------------------

class _StrictLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: _StrictLoader, node: yaml.MappingNode, deep: bool = False):
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in seen
        except TypeError:       # unhashable key; SafeLoader will complain itself
            continue
        if duplicate:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


# --------------------------------------------------------------------------
# Small checking helpers. Each appends to `problems` and returns a usable
# value or None, so validation carries on past the first fault.
# --------------------------------------------------------------------------

PERSON_RE = re.compile(r"[A-Za-z0-9]{1,10}")        # same rules as the command line
PREFIX_RE = re.compile(r"[A-Za-z0-9_-]{1,30}")

TOP_KEYS = {"store", "store_prefix", "people"}
PERSON_KEYS = {"accounts"}
ACCOUNT_KEYS = {"name", "account_type", "account_ref", "scheme_name", "opened", "closed", "sources"}
SOURCE_KEYS = {"type", "files"}


def _mapping(value: Any, where: str, allowed: set[str], required: set[str],
             problems: list[str]) -> dict | None:
    if not isinstance(value, dict):
        problems.append(f"{where}: expected a mapping (key: value pairs)")
        return None
    for key in value:
        if key not in allowed:
            problems.append(
                f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(allowed))})"
            )
    for key in sorted(required):
        if key not in value:
            problems.append(f"{where}: missing required key {key!r}")
    return value


def _text(value: Any, where: str, key: str, problems: list[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        hint = ""
        if isinstance(value, (bool, int, float)):
            hint = " (YAML turned it into a number or yes/no: put it in quotes)"
        problems.append(f"{where}: {key!r} must be non-empty text{hint}")
        return None
    return value.strip()


def _optional_date(value: Any, where: str, key: str, problems: list[str]) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        problems.append(f"{where}: {key!r} must be a date (YYYY-MM-DD), not a date and time")
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    problems.append(f"{where}: {key!r} must be a date written YYYY-MM-DD")
    return None


def _default_normaliser() -> Callable[[str], str]:
    from .models import normalise_account_type  # assumed: str -> str
    return normalise_account_type


def _resolve(base: Path, text: str) -> Path:
    p = Path(os.path.expanduser(text))
    return p if p.is_absolute() else base / p


def _expand(base: Path, pattern: str) -> list[Path]:
    """Files matching `pattern`, relative to `base`. Directories are ignored."""
    if Path(os.path.expanduser(pattern)).is_absolute():
        full = os.path.expanduser(pattern)
    else:
        full = os.path.join(glob.escape(str(base)), pattern)
    return sorted(Path(m) for m in glob.glob(full, recursive=True) if os.path.isfile(m))


# --------------------------------------------------------------------------
# The loader
# --------------------------------------------------------------------------

def load_data_file(
    path: str | Path,
    known_types: Collection[str],
    normalise_account_type: Callable[[str], str] | None = None,
) -> DataFile:
    """Read, validate and expand the data file; raise DataFileError listing every problem.

    `known_types` are the document-type names the adapters register (the CLI
    passes the registry's keys). `normalise_account_type` defaults to the one
    in models; it must return a valid type or raise ValueError/KeyError.
    """
    path = Path(path)
    problems: list[str] = []

    try:
        with open(path, encoding="utf-8") as fh:
            raw = yaml.load(fh, Loader=_StrictLoader)
    except OSError as exc:
        raise DataFileError(path, [f"cannot read the file ({exc.strerror or exc})"]) from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "context_mark", None) or getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        reason = getattr(exc, "problem", None) or "invalid YAML"
        raise DataFileError(path, [f"not valid YAML{where}: {reason}"]) from None

    base = path.resolve().parent
    top = _mapping(raw, "top level", TOP_KEYS, {"store", "people"}, problems)
    if top is None:
        raise DataFileError(path, problems)

    normalise = normalise_account_type or _default_normaliser()
    known = set(known_types)

    # ---- store ----------------------------------------------------------
    store_text = _text(top.get("store"), "top level", "store", problems) if "store" in top else None
    store_dir = _resolve(base, store_text) if store_text else None

    prefix_text = None
    if "store_prefix" in top:
        prefix_text = _text(top["store_prefix"], "top level", "store_prefix", problems)
        if prefix_text and not PREFIX_RE.fullmatch(prefix_text):
            problems.append("top level: 'store_prefix' may only contain letters, digits, "
                            "'-' and '_' (up to 30)")
            prefix_text = None

    # ---- people ---------------------------------------------------------
    people = top.get("people")
    if "people" in top and (not isinstance(people, dict) or not people):
        problems.append("people: expected a non-empty mapping of person -> accounts")
        people = None

    accounts: list[AccountSpec] = []
    people_seen: dict[str, str] = {}
    matched: dict[str, str] = {}         # real path -> "person / account / pattern"

    for person, body in (people or {}).items():
        pwhere = f"people.{person}"
        if not isinstance(person, str) or not person.strip():
            problems.append(
                f"people: person key {person!r} is not text (YAML reads bare NO/ON/Y/N "
                "as yes/no: put the key in quotes)"
            )
            continue
        if not PERSON_RE.fullmatch(person):
            problems.append(f"{pwhere}: person key must be short initials "
                            "(1-10 letters or digits)")
            continue
        if person.upper() in people_seen:
            problems.append(f"{pwhere}: same person as {people_seen[person.upper()]!r} "
                            "(people are upper-cased)")
            continue
        people_seen[person.upper()] = person
        pmap = _mapping(body, pwhere, PERSON_KEYS, {"accounts"}, problems)
        if pmap is None or "accounts" not in pmap:
            continue
        acct_list = pmap["accounts"]
        if not isinstance(acct_list, list) or not acct_list:
            problems.append(f"{pwhere}.accounts: expected a non-empty list")
            continue

        names_seen: set[str] = set()
        for i, entry in enumerate(acct_list, start=1):
            label = f"{pwhere}.accounts[{i}]"
            amap = _mapping(entry, label, ACCOUNT_KEYS,
                            {"name", "account_type", "sources"}, problems)
            if amap is None:
                continue

            name = _text(amap["name"], label, "name", problems) if "name" in amap else None
            if name:
                label = f"{pwhere}.accounts[{i}] {name!r}"
                if name in names_seen:
                    problems.append(f"{label}: duplicate account name for {person}")
                names_seen.add(name)

            account_type = None
            if "account_type" in amap:
                raw_type = _text(amap["account_type"], label, "account_type", problems)
                if raw_type:
                    try:
                        account_type = normalise(raw_type)
                    except (ValueError, KeyError):
                        account_type = None
                    if not account_type:
                        problems.append(
                            f"{label}: unknown account_type {raw_type!r} "
                            "(expected GIA, ISA, PENSION or SIPP)"
                        )

            account_ref = None
            if amap.get("account_ref") is not None:
                account_ref = _text(amap["account_ref"], label, "account_ref", problems)

            scheme_name = None
            if amap.get("scheme_name") is not None:
                scheme_name = _text(amap["scheme_name"], label, "scheme_name", problems)

            opened = _optional_date(amap.get("opened"), label, "opened", problems)
            closed = _optional_date(amap.get("closed"), label, "closed", problems)
            if opened and closed and opened > closed:
                problems.append(f"{label}: opened ({opened}) is after closed ({closed})")

            sources: list[SourceSpec] = []
            source_list = amap.get("sources")
            if "sources" in amap and (not isinstance(source_list, list) or not source_list):
                problems.append(f"{label}.sources: expected a non-empty list")
                source_list = []
            for j, sentry in enumerate(source_list or [], start=1):
                swhere = f"{label}.sources[{j}]"
                smap = _mapping(sentry, swhere, SOURCE_KEYS, {"type", "files"}, problems)
                if smap is None:
                    continue
                doc_type = None
                if "type" in smap:
                    doc_type = _text(smap["type"], swhere, "type", problems)
                    if doc_type and doc_type not in known:
                        problems.append(
                            f"{swhere}: unknown type {doc_type!r} "
                            f"(known: {', '.join(sorted(known))})"
                        )
                        doc_type = None
                patterns = smap.get("files")
                if "files" in smap:
                    if isinstance(patterns, str):
                        patterns = [patterns]
                    if not isinstance(patterns, list) or not patterns or not all(
                        isinstance(p, str) and p.strip() for p in patterns
                    ):
                        problems.append(
                            f"{swhere}: 'files' must be a glob string or a non-empty list of them"
                        )
                        patterns = []
                source_files: set[Path] = set()
                for pattern in patterns or []:
                    found = _expand(base, pattern.strip())
                    if not found:
                        problems.append(f"{swhere}: no files match {pattern!r}")
                        continue
                    for f in found:
                        key = os.path.realpath(f)
                        here = f"{person} / {name or '?'} / {pattern}"
                        if key in matched:
                            problems.append(
                                f"{swhere}: {f.name} is already matched by {matched[key]} "
                                f"(also by {here}); it would be ingested twice"
                            )
                        else:
                            matched[key] = here
                    source_files.update(found)
                if doc_type and source_files:
                    sources.append(SourceSpec(
                        doc_type, tuple(p.strip() for p in patterns), tuple(sorted(source_files))
                    ))

            if name and account_type:
                accounts.append(AccountSpec(
                    person=person, name=name, account_type=account_type,
                    account_ref=account_ref, opened=opened, closed=closed,
                    sources=tuple(sources),
                    scheme_name=scheme_name,
                ))

    # ---- store prefix: one prefix can hold several people ---------------
    store_prefix = prefix_text
    if store_prefix is None and isinstance(people, dict):
        keys = [k for k in people if isinstance(k, str)]
        if len(keys) == 1:
            store_prefix = keys[0].upper()
        elif len(keys) > 1:
            problems.append(
                "top level: several people but no 'store_prefix'; "
                "add one (all of them share one store)"
            )

    if problems:
        raise DataFileError(path, problems)
    assert store_dir is not None and store_prefix is not None
    return DataFile(path=path, store_dir=store_dir, store_prefix=store_prefix,
                    accounts=tuple(accounts))
