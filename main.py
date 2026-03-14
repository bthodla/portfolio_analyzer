"""
portfolio_analyzer/main.py
============================
Generic Portfolio Analyzer — command-line entry point.

Usage
------
    python main.py [config.yaml]

If config.yaml is omitted, the script looks for config.yaml in the same
directory as main.py.  Copy config_template.yaml, rename it config.yaml,
and edit it for your account before running.

Pipeline
---------
1. Load configuration  (config_loader.py)
2. Parse input files   (parsers/)
3. Clean data          (cleaner.py)      → issues list
4. Build positions     (analytics.py)   → DCA, G/L, cash flows
5. Fetch prices        (price_fetcher.py) → Yahoo Finance monthly history
6. Apply prices        (analytics.py)   → update current value, XIRR
7. Write Excel report  (report_writer.py) → 5-sheet workbook

Requirements
-------------
    pip install pyyaml openpyxl requests pdfplumber
"""

import os
import sys
import time

# ── Make sure sibling modules are importable when run directly ──────────────
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config_loader import load_config, get_input_format, get_output_file
from parsers       import get_parser
from cleaner       import DataCleaner
from analytics     import PositionAnalyzer
from price_fetcher import PriceFetcher
from report_writer import ReportWriter


def main():
    t0 = time.time()

    # ── Configuration ────────────────────────────────────────────────────────
    cfg_path = sys.argv[1] if len(sys.argv) >= 2 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "config.yaml"
    )

    print("Portfolio Analyzer")
    print("=" * 60)

    try:
        cfg = load_config(cfg_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)

    acct = cfg.get("account", {})
    print(f"  Account : {acct.get('name', '(unnamed)')}")
    if acct.get("number"):
        print(f"  Number  : {acct['number']}")
    print(f"  Format  : {cfg['input']['format'].upper()}")
    print(f"  Dir     : {cfg['input']['directory']}")
    print(f"  Output  : {get_output_file(cfg)}")
    print()

    # ── Parse ────────────────────────────────────────────────────────────────
    print("Step 1 / 5 — Parsing input files")
    parser = get_parser(cfg)
    transactions, snapshots = parser.parse_all()
    print(f"  → {len(transactions)} transactions,  {len(snapshots)} snapshots")
    print()

    # ── Clean ────────────────────────────────────────────────────────────────
    print("Step 2 / 5 — Cleaning data")
    cleaner = DataCleaner(cfg)
    transactions, snapshots, issues = cleaner.clean(transactions, snapshots)

    errors   = sum(1 for i in issues if i.severity == "ERROR")
    warnings = sum(1 for i in issues if i.severity == "WARNING")
    if issues:
        print(f"  ⚠  {errors} error(s),  {warnings} warning(s)  "
              f"(see 'Issues' sheet in output)")
        # Print only ERROR-level issues to console
        for issue in issues:
            if issue.severity == "ERROR":
                print(f"     {issue}")
    else:
        print("  ✓  No data quality issues")
    print()

    # ── Analyze ──────────────────────────────────────────────────────────────
    print("Step 3 / 5 — Building positions (DCA, G/L, cash flows)")
    analyzer  = PositionAnalyzer(cfg)
    positions = analyzer.build_positions(transactions, snapshots)

    n_active = sum(1 for p in positions.values() if p.status == "Active")
    n_closed = sum(1 for p in positions.values() if p.status == "Closed")
    print(f"  → {n_active} active positions,  {n_closed} closed positions")
    print()

    # ── Prices ───────────────────────────────────────────────────────────────
    price_data: dict = {}
    if cfg.get("price_history", {}).get("fetch_yahoo", True):
        print("Step 4 / 5 — Fetching price history (Yahoo Finance)")
        fetcher    = PriceFetcher(cfg)
        symbols    = [sym for sym, p in positions.items() if p.status == "Active"]
        price_data = fetcher.fetch(symbols)
        analyzer.apply_prices(positions, price_data)

        n_fetched = sum(1 for sym in symbols if sym in price_data)
        n_missing = len(symbols) - n_fetched
        print(f"  → {n_fetched} tickers fetched"
              + (f",  {n_missing} missing (see Issues sheet)" if n_missing else ""))
        print()

        # Add missing-price issues
        for sym, pos in positions.items():
            if pos.missing_price and pos.status == "Active":
                from models import DataIssue
                issues.append(DataIssue(
                    severity    = "WARNING",
                    source      = "Price",
                    source_file = "yahoo_finance",
                    record_date = None,
                    symbol      = sym,
                    field       = "current_price",
                    message     = (
                        "Could not fetch price from Yahoo Finance "
                        "(ticker may be delisted or unavailable). "
                        "Add to manual_prices in config.yaml."
                    ),
                ))
    else:
        print("Step 4 / 5 — Price fetch skipped (fetch_yahoo: false)")
        print()

    # ── Report ───────────────────────────────────────────────────────────────
    print("Step 5 / 5 — Writing Excel report")
    writer   = ReportWriter(cfg)
    out_path = writer.write(positions, transactions, snapshots, price_data, issues)
    elapsed  = time.time() - t0
    print(f"  ✓  Saved: {out_path}  ({elapsed:.1f}s)")
    print()

    # ── Summary ──────────────────────────────────────────────────────────────
    print("Summary")
    print("-" * 40)
    active_pos = [p for p in positions.values() if p.status == "Active"]
    total_cost = sum(p.effective_cost or 0 for p in active_pos)
    total_mv   = sum(p.current_value  or 0 for p in active_pos)
    total_gl   = sum(p.total_gl       or 0 for p in active_pos)
    gl_pct     = (total_gl / total_cost * 100) if total_cost else 0

    print(f"  Active positions : {n_active}")
    print(f"  Closed positions : {n_closed}")
    if total_cost:
        print(f"  Total cost basis : ${total_cost:,.2f}")
    if total_mv:
        print(f"  Current value    : ${total_mv:,.2f}")
    if total_gl is not None and total_cost:
        sign = "+" if total_gl >= 0 else ""
        print(f"  Total G/L        : {sign}${total_gl:,.2f}  ({sign}{gl_pct:.1f}%)")

    xirr_available = [p.xirr for p in active_pos if p.xirr is not None]
    if xirr_available:
        portfolio_xirr = sum(xirr_available) / len(xirr_available)
        print(f"  Avg position XIRR: {portfolio_xirr*100:.1f}%  "
              f"({len(xirr_available)}/{n_active} positions)")

    print()
    print("Done.")


if __name__ == "__main__":
    main()
