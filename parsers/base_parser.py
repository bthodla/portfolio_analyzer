"""
portfolio_analyzer/parsers/base_parser.py
Abstract base class for all input parsers.
"""

from abc import ABC, abstractmethod
from typing import List, Tuple

from models import Transaction, HoldingSnapshot


class BaseParser(ABC):
    """All parsers produce two lists: Transactions and HoldingSnapshots."""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    @abstractmethod
    def parse_all(self) -> Tuple[List[Transaction], List[HoldingSnapshot]]:
        """Parse all input files.

        Returns:
            transactions:  buy/sell/dividend/transfer events with dates
            snapshots:     point-in-time holdings positions from statements
        """
        ...

    def _input_files(self, extension: str) -> List[str]:
        """Return sorted list of files with the given extension from input dir."""
        import os
        directory = self.cfg["input"]["directory"]
        ext = extension.lower()
        return sorted([
            os.path.join(directory, f)
            for f in os.listdir(directory)
            if f.lower().endswith(ext)
        ])
