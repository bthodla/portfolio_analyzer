"""
portfolio_analyzer/models.py
=============================
Core data models shared across all modules.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date
from typing import Optional, List
from enum import Enum


# ---------------------------------------------------------------------------
# Transaction type enumeration
# ---------------------------------------------------------------------------

class TxnType(Enum):
    BUY          = "buy"
    SELL         = "sell"
    TRANSFER_IN  = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    DIVIDEND     = "dividend"
    REINVESTMENT = "reinvestment"
    FEE          = "fee"
    UNKNOWN      = "unknown"

    def is_inflow(self) -> bool:
        """Return True if this type represents money coming OUT of pocket (cost)."""
        return self in (TxnType.BUY, TxnType.TRANSFER_IN, TxnType.REINVESTMENT)

    def is_outflow(self) -> bool:
        """Return True if this type represents money coming BACK to investor."""
        return self in (TxnType.SELL, TxnType.TRANSFER_OUT, TxnType.DIVIDEND)


# ---------------------------------------------------------------------------
# Raw input records
# ---------------------------------------------------------------------------

@dataclass
class Transaction:
    """A single buy, sell, dividend, transfer, or other transaction event."""
    date:        date
    symbol:      Optional[str]        # ticker symbol; None if not identified
    description: str                  # human-readable description
    raw_type:    str                  # original type string from source
    txn_type:    TxnType
    quantity:    Optional[float]      # shares involved (positive = buy, negative = sell)
    price:       Optional[float]      # per-share price at transaction
    amount:      Optional[float]      # net cash amount (positive = received, negative = paid)
    cost_basis:  Optional[float]      # total cost basis (used for transfers-in)
    source_file: str                  # originating file name


@dataclass
class HoldingSnapshot:
    """A point-in-time snapshot of a holding from a statement."""
    date:          date
    symbol:        Optional[str]
    description:   str
    asset_type:    str                # "Equity", "Mutual Fund", etc.
    quantity:      Optional[float]
    cost_basis:    Optional[float]    # total cost basis ($)
    price:         Optional[float]    # market price per share
    market_value:  Optional[float]    # total market value ($)
    unrealized_gl: Optional[float]    # unrealized gain/loss ($)
    source_file:   str


# ---------------------------------------------------------------------------
# XIRR cash flow
# ---------------------------------------------------------------------------

@dataclass
class CashFlow:
    """A dated cash flow for XIRR computation.

    Convention:
        amount < 0  →  money leaving the investor's pocket (purchase, transfer-in)
        amount > 0  →  money received by the investor (sale, dividend, current value)
    """
    date:   date
    amount: float


# ---------------------------------------------------------------------------
# Analyzed position
# ---------------------------------------------------------------------------

@dataclass
class Position:
    """Fully-analyzed position for a single ticker symbol."""
    symbol:      str
    description: str
    asset_type:  str
    status:      str = "Active"       # "Active" or "Closed"

    # --- DCA tracking (transaction-based) ---
    txn_total_shares: float          = 0.0
    txn_total_cost:   float          = 0.0   # running cost basis from transactions
    dca_per_share:    Optional[float] = None  # txn_total_cost / txn_total_shares

    # --- Snapshot cost basis (fallback when no buy/sell transactions) ---
    snapshot_cost_basis: Optional[float] = None

    # Cost basis to use for G/L calculations (txn preferred, then snapshot)
    effective_cost:  Optional[float] = None

    # --- Realized G/L (from completed sales) ---
    realized_gl:     float           = 0.0
    realized_gl_pct: Optional[float] = None

    # --- Current market data ---
    current_quantity: Optional[float] = None
    current_price:    Optional[float] = None
    current_value:    Optional[float] = None

    # --- Unrealized G/L ---
    unrealized_gl:     Optional[float] = None
    unrealized_gl_pct: Optional[float] = None

    # --- Combined G/L ---
    total_gl:     Optional[float] = None
    total_gl_pct: Optional[float] = None

    # --- XIRR ---
    cash_flows: List[CashFlow] = field(default_factory=list)
    xirr:       Optional[float] = None

    # --- Metadata ---
    first_date:  Optional[date] = None
    last_date:   Optional[date] = None
    months_held: int            = 0

    # --- Data quality flags ---
    missing_symbol: bool = False
    missing_cost:   bool = False
    missing_price:  bool = False

    # --- Raw snapshots (kept for XIRR inference when no transactions) ---
    snapshots: List[HoldingSnapshot] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Data quality issue
# ---------------------------------------------------------------------------

@dataclass
class DataIssue:
    """A data quality problem identified during cleaning."""
    severity:    str   # "ERROR" or "WARNING"
    source:      str   # "Transaction" or "Snapshot"
    source_file: str
    record_date: Optional[date]
    symbol:      Optional[str]
    field:       str
    message:     str

    def __str__(self):
        date_str = self.record_date.strftime('%Y-%m-%d') if self.record_date else '?'
        sym_str  = self.symbol or '(no symbol)'
        return (f"[{self.severity}] {self.source} {date_str} {sym_str} "
                f"— {self.field}: {self.message}  [{self.source_file}]")
