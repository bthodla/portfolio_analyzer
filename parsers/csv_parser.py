"""
portfolio_analyzer/parsers/csv_parser.py
=========================================
Generic CSV parser.  Column names and transaction-type mappings are fully
configurable in config.yaml under the 'csv' section.

Supported CSV layouts
----------------------
Single flat file OR one CSV per month/year in the configured directory.
Rows with all-blank values in the configured "skip_rows_if_empty" columns
are silently dropped.

CSV section in config.yaml
----------------------------
csv:
  columns:
    date:             "Date"
    symbol:           "Symbol"
    description:      "Description"
    transaction_type: "Action"
    quantity:         "Quantity"
    price:            "Price"
    amount:           "Amount"
    cost_basis:       "Cost Basis"
  date_format: "%m/%d/%Y"
  transaction_types:
    buy:          ["Buy", "Reinvest Shares"]
    sell:         ["Sell"]
    transfer_in:  ["Transfer In"]
    transfer_out: ["Transfer Out"]
    dividend:     ["Dividend", "Cash Dividend"]
    reinvestment: ["Reinvest Shares"]
    fee:          ["Fee"]
  skip_rows_if_empty: ["date", "amount"]
"""

import csv
import os
from datetime import datetime
from typing import List, Tuple

from models import Transaction, HoldingSnapshot, TxnType
from .base_parser import BaseParser


class CsvParser(BaseParser):

    def parse_all(self) -> Tuple[List[Transaction], List[HoldingSnapshot]]:
        files = self._input_files(".csv")
        if not files:
            print(f"  WARNING: No .csv files found in {self.cfg['input']['directory']}")
            return [], []

        txn_type_map = self._build_txn_type_map()
        col_map      = self.cfg["csv"]["columns"]
        date_fmt     = self.cfg["csv"].get("date_format", "%m/%d/%Y")
        skip_fields  = self.cfg["csv"].get("skip_rows_if_empty", ["date", "amount"])

        all_transactions: List[Transaction] = []

        for filepath in files:
            fname = os.path.basename(filepath)
            print(f"  Parsing CSV: {fname}")
            try:
                txns = self._parse_file(
                    filepath, fname, col_map, date_fmt, skip_fields, txn_type_map
                )
                all_transactions.extend(txns)
                print(f"    → {len(txns)} transactions")
            except Exception as exc:
                print(f"  WARNING: Could not parse {fname}: {exc}")

        # CSV input is transaction-only; snapshots are empty
        all_transactions.sort(key=lambda t: t.date)
        return all_transactions, []

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_file(
        self, filepath, fname, col_map, date_fmt, skip_fields, txn_type_map
    ) -> List[Transaction]:
        results = []

        with open(filepath, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                return results

            # Build a normalised fieldname lookup (strip whitespace, case-insensitive)
            norm_fields = {f.strip().lower(): f for f in reader.fieldnames}

            # Map logical column names → actual CSV header (best-effort)
            resolved = {}
            for logical, desired_header in col_map.items():
                key = desired_header.strip().lower()
                if key in norm_fields:
                    resolved[logical] = norm_fields[key]
                # If not found the logical field just won't be populated

            for row in reader:
                # Skip rows that are empty in required fields
                skip = False
                for sf in skip_fields:
                    actual_col = resolved.get(sf)
                    if actual_col and not (row.get(actual_col) or "").strip():
                        skip = True
                        break
                if skip:
                    continue

                txn = self._row_to_transaction(
                    row, resolved, fname, date_fmt, txn_type_map
                )
                if txn is not None:
                    results.append(txn)

        return results

    def _row_to_transaction(
        self, row, resolved, fname, date_fmt, txn_type_map
    ):
        def _get(field: str):
            col = resolved.get(field)
            if col is None:
                return None
            return (row.get(col) or "").strip() or None

        # --- Date ---
        date_str = _get("date")
        if not date_str:
            return None
        try:
            txn_date = datetime.strptime(date_str, date_fmt).date()
        except ValueError:
            return None

        # --- Symbol ---
        symbol = _get("symbol")
        if symbol:
            symbol = symbol.upper().strip()

        # --- Description ---
        description = _get("description") or ""

        # --- Transaction type ---
        raw_type  = _get("transaction_type") or ""
        txn_type  = txn_type_map.get(raw_type.lower(), TxnType.UNKNOWN)

        # --- Numeric fields ---
        quantity   = _parse_number(_get("quantity"))
        price      = _parse_number(_get("price"))
        amount     = _parse_number(_get("amount"))
        cost_basis = _parse_number(_get("cost_basis"))

        return Transaction(
            date        = txn_date,
            symbol      = symbol,
            description = description,
            raw_type    = raw_type,
            txn_type    = txn_type,
            quantity    = quantity,
            price       = price,
            amount      = amount,
            cost_basis  = cost_basis,
            source_file = fname,
        )

    def _build_txn_type_map(self):
        """Flat map of raw_type_lower → TxnType enum value."""
        mapping = {}
        for enum_name, raw_values in self.cfg["csv"]["transaction_types"].items():
            try:
                enum_val = TxnType(enum_name)
            except ValueError:
                enum_val = TxnType.UNKNOWN
            for raw in raw_values:
                mapping[raw.lower()] = enum_val
        return mapping


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _parse_number(s):
    """Convert '1,234.56', '(1,234.56)', '-', None → float or None."""
    if s is None:
        return None
    s = s.strip().replace("$", "").replace(",", "")
    if s in ("", "-", "N/A", "N/C"):
        return None
    if s.startswith("(") and s.endswith(")"):
        try:
            return -float(s[1:-1])
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None
