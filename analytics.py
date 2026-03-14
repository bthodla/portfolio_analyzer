"""
portfolio_analyzer/analytics.py
=================================
Position building and financial analytics:

  * DCA (Dollar Cost Average) — two modes:
      - Transaction-based: exact DCA from buy/sell/transfer history
      - Snapshot-based: use the brokerage-reported cost basis; detect
        month-to-month changes to infer intermediate cash flows for XIRR

  * Gain / Loss — unrealized, realized, and combined

  * XIRR — pure Python Newton–Raphson; no SciPy dependency required.
    Falls back gracefully if cash flow data is insufficient.

Transaction-based DCA
----------------------
  BUY / REINVESTMENT:   shares += qty;  cost += amount_paid
  SELL:                 proportional cost reduction; realized_gl += proceeds - removed_cost
  TRANSFER_IN:          shares += qty;  cost += cost_basis_of_transfer
  TRANSFER_OUT:         proportional cost reduction  (treat like SELL at market value)
  DIVIDEND:             positive cash flow only (does not change DCA)

Snapshot-based cash-flow inference (for XIRR when no transactions)
--------------------------------------------------------------------
  For each position we walk through monthly snapshots in order and detect:
    • First appearance:         CF = -first_cost_basis   (initial investment)
    • Cost basis increase:      CF = -(new_cb - old_cb)  (additional purchase)
    • Quantity decrease:        CF = +est_proceeds       (partial sale at avg price)
    • Final (active):           CF = +current_market_value
    • Final (closed):           CF = +last_market_value
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from models import (
    CashFlow, HoldingSnapshot, Position, Transaction, TxnType
)


# ---------------------------------------------------------------------------
# XIRR  (Newton–Raphson, no external dependency)
# ---------------------------------------------------------------------------

def xirr(cash_flows: List[CashFlow],
         max_iter:   int   = 200,
         tol:        float = 1e-8,
         guess:      float = 0.10) -> Optional[float]:
    """
    Calculate XIRR (internal rate of return for irregular cash flows).

    Convention: negative amount = money out of pocket; positive = money received.
    Returns annualised rate as a decimal (e.g. 0.12 = 12 %) or None on failure.
    """
    if len(cash_flows) < 2:
        return None

    amounts = [cf.amount for cf in cash_flows]
    dates   = [cf.date   for cf in cash_flows]

    # Must have at least one positive and one negative cash flow
    if not any(a > 0 for a in amounts) or not any(a < 0 for a in amounts):
        return None

    d0    = min(dates)
    years = [(d - d0).days / 365.25 for d in dates]

    def _npv(r: float) -> float:
        try:
            return sum(a / (1.0 + r) ** t for a, t in zip(amounts, years))
        except (ZeroDivisionError, OverflowError):
            return float('nan')

    def _dnpv(r: float) -> float:
        try:
            return sum(-t * a / (1.0 + r) ** (t + 1.0)
                       for a, t in zip(amounts, years) if t > 0)
        except (ZeroDivisionError, OverflowError):
            return float('nan')

    for start_guess in (guess, 0.5, -0.05, 2.0, 0.01):
        rate = start_guess
        for _ in range(max_iter):
            npv_val  = _npv(rate)
            dnpv_val = _dnpv(rate)
            if math.isnan(npv_val) or math.isnan(dnpv_val) or abs(dnpv_val) < 1e-14:
                break
            new_rate = rate - npv_val / dnpv_val
            if new_rate <= -1.0:
                new_rate = -0.9999
            if abs(new_rate - rate) < tol:
                rate = new_rate
                break
            rate = new_rate
        if abs(_npv(rate)) < 0.01:
            return rate

    return None


# ---------------------------------------------------------------------------
# Position builder
# ---------------------------------------------------------------------------

class PositionAnalyzer:

    def __init__(self, cfg: dict):
        self.cfg       = cfg
        self.manual_cb = {
            k: v for k, v in cfg.get("manual_cost_basis", {}).items()
            if v is not None
        }
        self.manual_px = {
            k: v for k, v in cfg.get("manual_prices", {}).items()
            if v is not None
        }
        xirr_cfg           = cfg.get("analytics", {})
        self.xirr_max_iter = int(xirr_cfg.get("xirr_max_iterations", 200))
        self.xirr_tol      = float(xirr_cfg.get("xirr_tolerance",    1e-8))
        self.xirr_guess    = float(xirr_cfg.get("xirr_guess",        0.10))
        self.min_cost      = float(xirr_cfg.get("min_cost_for_xirr", 1.0))

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def build_positions(
        self,
        transactions: List[Transaction],
        snapshots:    List[HoldingSnapshot],
    ) -> Dict[str, Position]:
        """
        Build a Position object for every unique ticker.

        If buy/sell transactions exist for a ticker, they drive DCA.
        Otherwise snapshot cost basis is used.
        """
        positions: Dict[str, Position] = {}

        # ── 1. Build positions from snapshots (establishes all tickers) ──
        self._process_snapshots(snapshots, positions)

        # ── 2. Overlay DCA from transactions (if available) ──────────────
        if transactions:
            self._process_transactions(transactions, positions)

        # ── 3. Effective cost basis ───────────────────────────────────────
        for pos in positions.values():
            if pos.txn_total_cost > 0:
                pos.effective_cost = pos.txn_total_cost
                pos.dca_per_share  = (pos.txn_total_cost / pos.txn_total_shares
                                      if pos.txn_total_shares else None)
            else:
                pos.effective_cost = pos.snapshot_cost_basis

            # Manual override
            if pos.symbol in self.manual_cb and not pos.effective_cost:
                pos.effective_cost = self.manual_cb[pos.symbol]

        # ── 4. Unrealized G/L ─────────────────────────────────────────────
        for pos in positions.values():
            _compute_unrealized_gl(pos)

        # ── 5. Combined G/L ──────────────────────────────────────────────
        for pos in positions.values():
            _compute_total_gl(pos)

        # ── 6. XIRR cash flows ───────────────────────────────────────────
        for pos in positions.values():
            self._build_cash_flows(pos, transactions)

        # ── 7. Compute XIRR ──────────────────────────────────────────────
        for pos in positions.values():
            if pos.cash_flows and (pos.effective_cost or 0) >= self.min_cost:
                pos.xirr = xirr(
                    pos.cash_flows,
                    max_iter = self.xirr_max_iter,
                    tol      = self.xirr_tol,
                    guess    = self.xirr_guess,
                )

        return positions

    # ------------------------------------------------------------------
    # Apply current prices (called after price fetch)
    # ------------------------------------------------------------------

    def apply_prices(
        self,
        positions:  Dict[str, Position],
        price_data: Dict[str, list],     # symbol → list of {date, close} dicts
    ) -> None:
        """
        Update current_price and current_value for active positions.
        Also adds the terminal cash flow for XIRR and recomputes XIRR.
        """
        today = date.today()

        for sym, pos in positions.items():
            if pos.status != "Active":
                continue

            # Manual price takes precedence over fetched price
            price = self.manual_px.get(sym)

            if price is None and sym in price_data and price_data[sym]:
                # Use the latest available monthly close
                latest = max(price_data[sym], key=lambda r: r["date"])
                price  = latest["close"]

            if price is None:
                pos.missing_price = True
                continue

            pos.current_price = price
            qty = pos.current_quantity
            if qty is not None:
                pos.current_value = price * qty

            # Recompute unrealized G/L with fetched price
            _compute_unrealized_gl(pos)
            _compute_total_gl(pos)

            # Update / add terminal cash flow for XIRR
            if pos.current_value and pos.effective_cost:
                # Remove any previous terminal CF (positive CFs at or near today)
                pos.cash_flows = [
                    cf for cf in pos.cash_flows
                    if cf.amount < 0 or (today - cf.date).days > 30
                ]
                pos.cash_flows.append(CashFlow(date=today, amount=pos.current_value))
                pos.xirr = xirr(
                    pos.cash_flows,
                    max_iter = self.xirr_max_iter,
                    tol      = self.xirr_tol,
                    guess    = self.xirr_guess,
                )

    # ------------------------------------------------------------------
    # Internal: snapshot processing
    # ------------------------------------------------------------------

    def _process_snapshots(
        self,
        snapshots: List[HoldingSnapshot],
        positions: Dict[str, Position],
    ) -> None:
        """Ingest snapshots: establish positions, track dates, collect snapshots."""
        for snap in snapshots:
            sym = snap.symbol
            if not sym:
                continue

            if sym not in positions:
                positions[sym] = Position(
                    symbol      = sym,
                    description = snap.description,
                    asset_type  = snap.asset_type,
                    first_date  = snap.date,
                    last_date   = snap.date,
                )

            pos = positions[sym]
            pos.snapshots.append(snap)

            if pos.first_date is None or snap.date < pos.first_date:
                pos.first_date = snap.date
            if pos.last_date  is None or snap.date > pos.last_date:
                pos.last_date  = snap.date

        # After collecting all snapshots, set snapshot-based cost basis
        # from the MOST RECENT snapshot, and set current quantity/value
        latest_snap_date = max(
            (s.date for pos in positions.values() for s in pos.snapshots),
            default=None
        )

        for pos in positions.values():
            if not pos.snapshots:
                continue
            pos.snapshots.sort(key=lambda s: s.date)

            latest = max(pos.snapshots, key=lambda s: s.date)

            # Snapshot cost basis: use latest snapshot's cost_basis
            if latest.cost_basis is not None:
                pos.snapshot_cost_basis = latest.cost_basis
            elif pos.symbol in self.manual_cb:
                pos.snapshot_cost_basis = self.manual_cb[pos.symbol]

            pos.current_quantity = latest.quantity
            pos.current_price    = latest.price
            pos.current_value    = latest.market_value

            # Determine status: Active if latest snapshot is at the global latest date
            if latest_snap_date and latest.date == latest_snap_date:
                pos.status = "Active"
            else:
                pos.status = "Closed"

            # Months held = distinct YYYY-MM values across all snapshots
            months = set(s.date.strftime('%Y-%m') for s in pos.snapshots)
            pos.months_held = len(months)

    # ------------------------------------------------------------------
    # Internal: transaction processing (DCA)
    # ------------------------------------------------------------------

    def _process_transactions(
        self,
        transactions: List[Transaction],
        positions:    Dict[str, Position],
    ) -> None:
        """Walk transactions in order to build DCA cost basis per position."""
        for txn in sorted(transactions, key=lambda t: t.date):
            sym = txn.symbol
            if not sym:
                continue

            # Ensure position exists (transactions may introduce symbols
            # not seen in snapshots, e.g. already-sold positions)
            if sym not in positions:
                positions[sym] = Position(
                    symbol      = sym,
                    description = txn.description,
                    asset_type  = "Unknown",
                    first_date  = txn.date,
                    last_date   = txn.date,
                    status      = "Closed",
                )

            pos = positions[sym]
            if pos.first_date is None or txn.date < pos.first_date:
                pos.first_date = txn.date
            if pos.last_date  is None or txn.date > pos.last_date:
                pos.last_date  = txn.date

            qty    = txn.quantity or 0.0
            amount = txn.amount   or 0.0   # positive = received

            if txn.txn_type in (TxnType.BUY, TxnType.REINVESTMENT):
                cost_paid = (txn.cost_basis
                             if txn.cost_basis is not None
                             else abs(amount))
                if qty > 0:
                    pos.txn_total_shares += qty
                    pos.txn_total_cost   += cost_paid

            elif txn.txn_type == TxnType.TRANSFER_IN:
                cost_in = (txn.cost_basis
                           if txn.cost_basis is not None
                           else abs(amount))
                if qty > 0:
                    pos.txn_total_shares += qty
                    pos.txn_total_cost   += cost_in

            elif txn.txn_type in (TxnType.SELL, TxnType.TRANSFER_OUT):
                if pos.txn_total_shares > 0 and abs(qty) > 0:
                    shares_sold  = abs(qty)
                    dca_cost     = pos.txn_total_cost / pos.txn_total_shares
                    removed_cost = dca_cost * shares_sold
                    proceeds     = abs(amount) if amount else (
                        (txn.price or dca_cost) * shares_sold
                    )
                    pos.realized_gl       += proceeds - removed_cost
                    pos.txn_total_shares  -= shares_sold
                    pos.txn_total_cost    -= removed_cost
                    if pos.txn_total_shares < 1e-6:
                        pos.txn_total_shares = 0.0
                        pos.txn_total_cost   = 0.0

            # DIVIDEND: no DCA impact (recorded as positive cash flow for XIRR)

    # ------------------------------------------------------------------
    # Internal: XIRR cash flow construction
    # ------------------------------------------------------------------

    def _build_cash_flows(
        self,
        pos:          Position,
        transactions: List[Transaction],
    ) -> None:
        """Populate pos.cash_flows for XIRR computation."""
        sym = pos.symbol

        # ── Transaction-based cash flows (most accurate) ──────────────
        txn_cfs = _cfs_from_transactions(sym, transactions)
        if txn_cfs:
            pos.cash_flows = txn_cfs
            # Terminal cash flow (current value) added in apply_prices()
            return

        # ── Snapshot-based cash flow inference (fallback) ─────────────
        if not pos.snapshots:
            return

        snaps = sorted(pos.snapshots, key=lambda s: s.date)
        cfs: List[CashFlow] = []

        # Initial investment = first snapshot's cost basis
        first = snaps[0]
        if first.cost_basis and first.cost_basis > 0:
            cfs.append(CashFlow(date=first.date, amount=-first.cost_basis))

        # Walk consecutive snapshots to detect additional investments / sales
        for prev, curr in zip(snaps, snaps[1:]):
            prev_cb  = prev.cost_basis or 0.0
            curr_cb  = curr.cost_basis or 0.0
            prev_qty = prev.quantity   or 0.0
            curr_qty = curr.quantity   or 0.0

            cb_delta  = curr_cb - prev_cb

            if abs(cb_delta) < 5.0 and abs(curr_qty - prev_qty) < 0.001:
                # No material change — nothing to record
                continue

            if curr_qty > prev_qty + 0.001:
                # More shares: additional investment
                # Amount invested ≈ increase in cost basis
                additional = curr_cb - prev_cb
                if additional > 1.0:
                    cfs.append(CashFlow(date=curr.date, amount=-additional))

            elif curr_qty < prev_qty - 0.001:
                # Fewer shares: partial or full sale
                avg_price    = prev.price or (prev_cb / prev_qty if prev_qty else 0)
                shares_sold  = prev_qty - curr_qty
                est_proceeds = shares_sold * avg_price
                if est_proceeds > 0:
                    cfs.append(CashFlow(date=curr.date, amount=est_proceeds))

        # Terminal cash flow for CLOSED positions (added here; active ones
        # get it in apply_prices after Yahoo Finance fetch)
        if pos.status == "Closed":
            last_snap = snaps[-1]
            if last_snap.market_value and last_snap.market_value > 0:
                cfs.append(CashFlow(date=last_snap.date, amount=last_snap.market_value))
        else:
            # Preliminary terminal CF using snapshot market value
            # (will be updated by apply_prices with Yahoo-fetched price)
            if pos.current_value and pos.current_value > 0:
                cfs.append(CashFlow(date=snaps[-1].date, amount=pos.current_value))

        # Include dividend CFs from transactions for this symbol
        for txn in transactions:
            if txn.symbol == sym and txn.txn_type == TxnType.DIVIDEND:
                if txn.amount and txn.amount > 0:
                    cfs.append(CashFlow(date=txn.date, amount=txn.amount))

        pos.cash_flows = sorted(cfs, key=lambda c: c.date)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _cfs_from_transactions(
    sym: str,
    transactions: List[Transaction],
) -> List[CashFlow]:
    """Build XIRR cash flows from actual buy/sell transactions for a symbol."""
    cfs = []
    for txn in transactions:
        if txn.symbol != sym:
            continue
        if txn.txn_type in (TxnType.BUY, TxnType.REINVESTMENT):
            cost = txn.cost_basis or abs(txn.amount or 0)
            if cost > 0:
                cfs.append(CashFlow(date=txn.date, amount=-cost))
        elif txn.txn_type == TxnType.TRANSFER_IN:
            cost = txn.cost_basis or abs(txn.amount or 0)
            if cost > 0:
                cfs.append(CashFlow(date=txn.date, amount=-cost))
        elif txn.txn_type in (TxnType.SELL, TxnType.TRANSFER_OUT):
            proceeds = abs(txn.amount or 0)
            if proceeds > 0:
                cfs.append(CashFlow(date=txn.date, amount=proceeds))
        elif txn.txn_type == TxnType.DIVIDEND:
            div = txn.amount or 0
            if div > 0:
                cfs.append(CashFlow(date=txn.date, amount=div))
    return sorted(cfs, key=lambda c: c.date)


def _compute_unrealized_gl(pos: Position) -> None:
    cv = pos.current_value
    ec = pos.effective_cost
    if cv is not None and ec is not None and ec > 0:
        pos.unrealized_gl     = cv - ec
        pos.unrealized_gl_pct = pos.unrealized_gl / ec
    else:
        pos.unrealized_gl     = None
        pos.unrealized_gl_pct = None


def _compute_total_gl(pos: Position) -> None:
    ugl = pos.unrealized_gl or 0.0
    rgl = pos.realized_gl   or 0.0
    ec  = pos.effective_cost

    if ec and ec > 0:
        total = ugl + rgl
        pos.total_gl     = total
        pos.total_gl_pct = total / ec
    else:
        pos.total_gl     = None
        pos.total_gl_pct = None

    if pos.realized_gl and ec and ec > 0:
        pos.realized_gl_pct = pos.realized_gl / ec
