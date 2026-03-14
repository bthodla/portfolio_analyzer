"""
portfolio_analyzer/cleaner.py
================================
Data cleaning pipeline.

Steps
------
1. Remove HoldingSnapshot rows where every numeric field is None
   (completely empty rows — remnants of PDF page breaks).
2. Flag snapshots with no ticker symbol.
3. Flag snapshots with None cost_basis (positions with N/A cost basis in PDFs).
4. Apply manual_cost_basis overrides from config.
5. Remove Transaction rows where date and amount are both None.
6. Flag transactions with no ticker symbol.
7. Collect DataIssue records for the Issues sheet in the Excel report.
"""

from typing import List, Tuple

from models import Transaction, HoldingSnapshot, DataIssue


class DataCleaner:

    def __init__(self, cfg: dict):
        self.cfg              = cfg
        self.manual_cb        = {
            k: v for k, v in cfg.get("manual_cost_basis", {}).items()
            if v is not None
        }

    def clean(
        self,
        transactions: List[Transaction],
        snapshots:    List[HoldingSnapshot],
    ) -> Tuple[List[Transaction], List[HoldingSnapshot], List[DataIssue]]:
        """
        Clean and validate the parsed data.

        Returns:
            transactions:  cleaned transaction list
            snapshots:     cleaned snapshot list (with manual_cost_basis applied)
            issues:        list of DataIssue objects for the Issues sheet
        """
        issues: List[DataIssue] = []

        # ── Snapshots ──────────────────────────────────────────────────────
        clean_snaps = []
        for snap in snapshots:
            # Drop completely empty numeric rows
            if _all_numeric_none(snap):
                continue

            # Apply manual cost basis overrides
            if snap.symbol and snap.symbol in self.manual_cb:
                snap.cost_basis = self.manual_cb[snap.symbol]
                if snap.market_value is not None and snap.cost_basis is not None:
                    snap.unrealized_gl = snap.market_value - snap.cost_basis

            # Flag missing symbol
            if not snap.symbol:
                issues.append(DataIssue(
                    severity    = "WARNING",
                    source      = "Snapshot",
                    source_file = snap.source_file,
                    record_date = snap.date,
                    symbol      = None,
                    field       = "symbol",
                    message     = f"No ticker symbol — description: {snap.description[:60]!r}",
                ))

            # Flag missing cost basis (after override attempt)
            if snap.cost_basis is None:
                issues.append(DataIssue(
                    severity    = "WARNING",
                    source      = "Snapshot",
                    source_file = snap.source_file,
                    record_date = snap.date,
                    symbol      = snap.symbol,
                    field       = "cost_basis",
                    message     = (
                        "Cost basis is N/A — likely a transferred-in position. "
                        "Add to manual_cost_basis in config.yaml to enable G/L and XIRR."
                    ),
                ))

            # Flag missing market price
            if snap.price is None and snap.market_value is None:
                issues.append(DataIssue(
                    severity    = "WARNING",
                    source      = "Snapshot",
                    source_file = snap.source_file,
                    record_date = snap.date,
                    symbol      = snap.symbol,
                    field       = "price",
                    message     = "Both market_price and market_value are None.",
                ))

            clean_snaps.append(snap)

        # Deduplicate snapshots (same date + symbol may appear in multiple PDFs)
        clean_snaps = _deduplicate_snapshots(clean_snaps)

        # ── Transactions ───────────────────────────────────────────────────
        clean_txns = []
        for txn in transactions:
            if txn.date is None and txn.amount is None:
                continue

            # Flag missing symbol for buy/sell/transfer transactions
            from models import TxnType
            if not txn.symbol and txn.txn_type in (
                TxnType.BUY, TxnType.SELL, TxnType.TRANSFER_IN, TxnType.TRANSFER_OUT
            ):
                issues.append(DataIssue(
                    severity    = "WARNING",
                    source      = "Transaction",
                    source_file = txn.source_file,
                    record_date = txn.date,
                    symbol      = None,
                    field       = "symbol",
                    message     = f"No ticker symbol — description: {txn.description[:60]!r}",
                ))

            # Flag buy/sell transactions with no cost information
            if txn.txn_type in (TxnType.BUY, TxnType.TRANSFER_IN):
                if txn.amount is None and txn.cost_basis is None:
                    issues.append(DataIssue(
                        severity    = "WARNING",
                        source      = "Transaction",
                        source_file = txn.source_file,
                        record_date = txn.date,
                        symbol      = txn.symbol,
                        field       = "amount/cost_basis",
                        message     = "BUY/TRANSFER_IN with no amount or cost_basis — excluded from DCA.",
                    ))

            clean_txns.append(txn)

        # Deduplicate by exact (date, symbol, type, amount)
        clean_txns = _deduplicate_transactions(clean_txns)

        # ── Summary ────────────────────────────────────────────────────────
        errors   = sum(1 for i in issues if i.severity == "ERROR")
        warnings = sum(1 for i in issues if i.severity == "WARNING")
        print(f"  Cleaning: {len(clean_snaps)} snapshots, {len(clean_txns)} transactions "
              f"({errors} errors, {warnings} warnings)")

        return clean_txns, clean_snaps, issues


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _all_numeric_none(snap: HoldingSnapshot) -> bool:
    """Return True if all numeric fields are None (completely empty row)."""
    return (
        snap.quantity     is None and
        snap.cost_basis   is None and
        snap.price        is None and
        snap.market_value is None
    )


def _deduplicate_snapshots(snaps: List[HoldingSnapshot]) -> List[HoldingSnapshot]:
    """Keep only one snapshot per (date, symbol).  Later files win on duplicates."""
    seen   = {}
    for snap in snaps:
        key = (snap.date, snap.symbol or snap.description)
        seen[key] = snap   # last write wins
    return sorted(seen.values(), key=lambda s: (s.date, s.symbol or ''))


def _deduplicate_transactions(txns: List[Transaction]) -> List[Transaction]:
    """Remove exact duplicates (same date/symbol/type/amount from multiple files)."""
    seen = set()
    out  = []
    for txn in txns:
        key = (txn.date, txn.symbol, txn.raw_type, txn.amount)
        if key not in seen:
            seen.add(key)
            out.append(txn)
    return out
