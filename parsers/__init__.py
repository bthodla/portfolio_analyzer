"""
portfolio_analyzer/parsers/__init__.py
Factory that returns the correct parser based on config.
"""

from .base_parser import BaseParser


def get_parser(cfg: dict) -> BaseParser:
    """Return an instantiated parser for the configured input format."""
    fmt = cfg["input"]["format"].lower()

    if fmt == "csv":
        from .csv_parser import CsvParser
        return CsvParser(cfg)

    if fmt == "pdf":
        profile = cfg["input"].get("profile", "merrill_edge").lower()
        if profile == "merrill_edge":
            from .pdf_merrill_edge import MerrillEdgePdfParser
            return MerrillEdgePdfParser(cfg)
        raise ValueError(
            f"Unknown PDF profile '{profile}'. "
            f"Supported profiles: merrill_edge"
        )

    raise ValueError(f"Unsupported input format '{fmt}'. Use 'pdf' or 'csv'.")
