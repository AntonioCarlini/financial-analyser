"""Provider adapters. Register new ones here.

An adapter class needs:
    name: str
    version: str          # bump when parsing logic changes
    coverage: str         # "monthly" or "ranges", selects the gap report
    discoverer            # object with discover(directory) -> (files, ignored)
    needs_account_type    # optional, default False: True if reports don't say GIA/ISA/PENSION
    read(path) -> ParsedDocument      # extract text from the file, then parse_text
    parse_text(text) -> ParsedDocument  # pure: needed by the test suite
"""
from .freetrade import FreetradeParser
from .investengine import InvestEngineParser
from .trading212 import Trading212Parser

PROVIDERS = {cls.name: cls for cls in (FreetradeParser, InvestEngineParser, Trading212Parser)}
