"""Provider adapters. Register new ones here.

An adapter class needs:
    name: str             # the provider, stored in every store row: never rename it
    version: str          # bump when parsing logic changes
    coverage: str         # "monthly" or "ranges", selects the gap report
    discoverer            # a Discoverer (see discovery.py): classify(path) and discover(directory)
    needs_account_type    # optional, default False: True if reports don't say GIA/ISA/PENSION
    read(path) -> ParsedDocument      # extract text from the file, then parse_text
    parse_text(text) -> ParsedDocument  # pure: needed by the test suite
    coverage: str         # "monthly", "ranges" or "events" (no gap report)

Two registries:
    PROVIDERS       provider name -> adapter; used by the single-directory command (--provider)
    DOCUMENT_TYPES  document-type name -> adapter; used by `type:` in the data file.
                    A document type names the provider AND the kind of document
                    (e.g. trading212-activity-statement), so one provider can have several.
"""
from .freetrade import FreetradeParser
from .investengine import InvestEngineParser
from .trading212 import Trading212Parser
from .scottishwidows import ScottishWidowsContractNoteParser

PROVIDERS = {cls.name: cls for cls in (FreetradeParser, InvestEngineParser,
                                       ScottishWidowsContractNoteParser, Trading212Parser)}

DOCUMENT_TYPES = {
    "freetrade-statement": FreetradeParser,
    "investengine-cash-statement": InvestEngineParser,
    "trading212-activity-statement": Trading212Parser,
    "scottishwidows-contract-note": ScottishWidowsContractNoteParser,
}
