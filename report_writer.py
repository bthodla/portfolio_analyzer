"""
portfolio_analyzer/report_writer.py
=====================================
Generates the Excel workbook output.

Sheets produced
----------------
1. Position Summary  — one row per ticker: DCA, G/L, XIRR (main deliverable)
2. Issues            — data quality warnings/errors flagged during cleaning
3. Holdings History  — all snapshot rows (date × symbol grid)
4. Transactions      — all parsed transactions
5. Price History     — monthly close prices per ticker

Styling conventions
--------------------
* Dark blue (#1F4E79) column headers, white text
* Alternating row shading (white / light blue)
* Positive G/L → green; negative G/L → red (via Excel number formats)
* Percentage columns: stored as decimals (0.12 = 12%)
* Monetary columns: stored as floats, formatted as $#,##0.00
"""

import os
from datetime import date, datetime
from typing import Dict, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from models import DataIssue, HoldingSnapshot, Position, Transaction


# ---------------------------------------------------------------------------
# Style constants
# ---------------------------------------------------------------------------

THIN       = Side(style="thin",   color="B8CCE4")
BORDER     = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

DARK_BLUE  = "1F4E79"
MID_BLUE   = "2E75B6"
LIGHT_BLUE = "DEEAF1"
ALT_BLUE   = "BDD7EE"
WHITE      = "FFFFFF"
GREEN_BG   = "E2EFDA"
ALT_GREEN  = "C6EFCE"
GREY_BG    = "F2F2F2"
ALT_GREY   = "E8E8E8"
TOTAL_BG   = "BDD7EE"
WARN_BG    = "FFF2CC"
ERR_BG     = "FCE4D6"

HDR_FILL   = PatternFill("solid", start_color=DARK_BLUE)
SEC_FILL   = PatternFill("solid", start_color=MID_BLUE)
TOTAL_FILL = PatternFill("solid", start_color=TOTAL_BG)
WHITE_FILL = PatternFill("solid", start_color=WHITE)
ALT_FILL   = PatternFill("solid", start_color=LIGHT_BLUE)

HDR_FONT   = Font(bold=True, color=WHITE,     name="Arial", size=10)
SEC_FONT   = Font(bold=True, color=WHITE,     name="Arial", size=10)
BODY_FONT  = Font(name="Arial", size=10)
BOLD_FONT  = Font(bold=True,  name="Arial", size=10)
RED_FONT   = Font(name="Arial", size=10, color="C00000")
ITALIC     = Font(italic=True, color="595959", name="Arial", size=9)

MONEY_FMT   = "$#,##0.00"
MONEY_GL    = "$#,##0.00;[Red]($#,##0.00)"
PCT_FMT     = "0.00%"
PCT_GL      = "0.00%;[Red](0.00%)"
QTY_FMT     = "#,##0.####"
DATE_FMT    = "MMM-YYYY"
DATE_FULL   = "MM/DD/YYYY"
INT_FMT     = "#,##0"


# ---------------------------------------------------------------------------
# Low-level cell helper
# ---------------------------------------------------------------------------

def _c(ws, row, col, value=None, *, font=None, fill=None, fmt=None,
       halign="left", valign="center", wrap=False, border=True):
    cell = ws.cell(row, col)
    if value is not None:
        cell.value = value
    if font   is not None: cell.font          = font
    if fill   is not None: cell.fill          = fill
    if fmt    is not None: cell.number_format = fmt
    if border:             cell.border        = BORDER
    cell.alignment = Alignment(
        horizontal=halign, vertical=valign, wrap_text=wrap
    )
    return cell


def _row_fill(n: int, active: bool = True):
    if active:
        return ALT_FILL if n % 2 == 0 else WHITE_FILL
    return PatternFill("solid", start_color=(ALT_GREY if n % 2 == 0 else GREY_BG))


# ---------------------------------------------------------------------------
# ReportWriter
# ---------------------------------------------------------------------------

class ReportWriter:

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def write(
        self,
        positions:  Dict[str, Position],
        transactions: List[Transaction],
        snapshots:    List[HoldingSnapshot],
        price_data:   Dict[str, list],
        issues:       List[DataIssue] = None,
    ) -> str:
        out_path = self.cfg["output"]["file"]
        wb       = openpyxl.Workbook()
        wb.remove(wb.active)

        self._sheet_position_summary(wb, positions)
        self._sheet_issues(wb, issues or [])
        self._sheet_holdings_history(wb, snapshots)
        self._sheet_transactions(wb, transactions)
        self._sheet_price_history(wb, price_data)

        wb.save(out_path)
        return out_path

    # ==================================================================
    # Sheet 1 — Position Summary
    # ==================================================================

    def _sheet_position_summary(
        self, wb, positions: Dict[str, Position]
    ) -> None:
        ws = wb.create_sheet("Position Summary")

        active = sorted(
            [p for p in positions.values() if p.status == "Active"],
            key=lambda p: (0 if p.asset_type == "Equity" else 1, p.symbol)
        )
        closed = sorted(
            [p for p in positions.values() if p.status == "Closed"],
            key=lambda p: (0 if p.asset_type == "Equity" else 1, p.symbol)
        )

        COLS = [
            # (header, width, halign, fmt)
            ("Symbol",                8,  "center", "@"),
            ("Type",                 12,  "center", "@"),
            ("Description",          28,  "left",   "@"),
            ("Status",                9,  "center", "@"),
            ("First\nMonth",         11,  "center", DATE_FMT),
            ("Latest\nMonth",        11,  "center", DATE_FMT),
            ("Months\nHeld",          8,  "center", INT_FMT),
            ("Qty",                   9,  "right",  "#,##0.####"),
            ("Cost\nBasis ($)",       13, "right",  MONEY_FMT),
            ("DCA /\nShare ($)",      12, "right",  MONEY_FMT),
            ("Mkt\nPrice ($)",        12, "right",  MONEY_FMT),
            ("Market\nValue ($)",     13, "right",  MONEY_FMT),
            ("Unrlzd\nG/L ($)",       13, "right",  MONEY_GL),
            ("Unrlzd\nG/L (%)",       10, "right",  PCT_GL),
            ("Realized\nG/L ($)",     13, "right",  MONEY_GL),
            ("Total\nG/L ($)",        13, "right",  MONEY_GL),
            ("Total\nG/L (%)",        10, "right",  PCT_GL),
            ("XIRR",                  10, "right",  PCT_GL),
        ]
        NCOLS = len(COLS)
        row   = 1

        # ── Active section ────────────────────────────────────────────
        latest_label = ""
        if active:
            ld = max(p.last_date for p in active if p.last_date)
            latest_label = f" — {ld.strftime('%B %Y')}"

        row = self._section_header(ws, row, NCOLS,
                                   f"ACTIVE POSITIONS{latest_label}  ({len(active)})")
        row = self._col_headers(ws, row, COLS)

        for i, pos in enumerate(active):
            row = self._pos_row(ws, row, pos, COLS, active=True, alt=(i % 2 == 1))

        row = self._totals_row(ws, row, active, COLS, NCOLS)

        ws.row_dimensions[row].height = 6
        row += 1

        # ── Closed section ────────────────────────────────────────────
        if closed:
            row = self._section_header(ws, row, NCOLS,
                                       f"CLOSED / SOLD POSITIONS  ({len(closed)})")
            row = self._col_headers(ws, row, COLS)
            for i, pos in enumerate(closed):
                row = self._pos_row(ws, row, pos, COLS, active=False, alt=(i % 2 == 1))
            row += 1

        # ── Footnote ─────────────────────────────────────────────────
        ws.merge_cells(start_row=row, start_column=1,
                       end_row=row, end_column=NCOLS)
        c = ws.cell(row, 1)
        c.value = (
            "DCA = Dollar Cost Average (total cost ÷ shares held).  "
            "XIRR = annualised IRR computed from dated cash flows using Newton-Raphson.  "
            "Snapshot-based XIRR infers cash flows from month-to-month statement changes.  "
            f"Generated {datetime.today().strftime('%Y-%m-%d')}."
        )
        c.font      = ITALIC
        c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        ws.row_dimensions[row].height = 28

        ws.freeze_panes = "A3"

    def _section_header(self, ws, row, ncols, label):
        ws.merge_cells(start_row=row, start_column=1,
                       end_row=row, end_column=ncols)
        c = ws.cell(row, 1)
        c.value     = label
        c.font      = SEC_FONT
        c.fill      = SEC_FILL
        c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[row].height = 18
        return row + 1

    def _col_headers(self, ws, row, cols):
        for col, (lbl, width, _, _) in enumerate(cols, 1):
            _c(ws, row, col, lbl,
               font=HDR_FONT, fill=HDR_FILL, halign="center", wrap=True)
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.row_dimensions[row].height = 36
        return row + 1

    def _pos_row(self, ws, row, pos: Position, cols, active: bool, alt: bool):
        if active:
            fill = PatternFill("solid", start_color=(ALT_GREEN if alt else GREEN_BG))
        else:
            fill = PatternFill("solid", start_color=(ALT_GREY if alt else GREY_BG))

        values = [
            pos.symbol,
            pos.asset_type,
            pos.description,
            pos.status,
            pos.first_date,
            pos.last_date,
            pos.months_held,
            pos.current_quantity,
            pos.effective_cost,
            pos.dca_per_share,
            pos.current_price,
            pos.current_value,
            pos.unrealized_gl,
            pos.unrealized_gl_pct,
            pos.realized_gl if pos.realized_gl else None,
            pos.total_gl,
            pos.total_gl_pct,
            pos.xirr,
        ]

        for col, ((_, _, halign, fmt), val) in enumerate(zip(cols, values), 1):
            _c(ws, row, col, val,
               font=BODY_FONT, fill=fill, fmt=fmt, halign=halign)

        ws.row_dimensions[row].height = 16
        return row + 1

    def _totals_row(self, ws, row, active, cols, ncols):
        total_cb  = _safe_sum(p.effective_cost for p in active)
        total_mv  = _safe_sum(p.current_value  for p in active)
        total_ugl = _safe_sum(p.unrealized_gl  for p in active)
        total_rgl = _safe_sum(p.realized_gl    for p in active)
        total_gl  = (total_ugl or 0) + (total_rgl or 0)
        pct_ugl   = (total_ugl / total_cb) if total_cb else None
        pct_gl    = (total_gl  / total_cb) if total_cb else None

        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        c = ws.cell(row, 1)
        c.value     = "ACTIVE PORTFOLIO TOTAL"
        c.font      = BOLD_FONT
        c.fill      = TOTAL_FILL
        c.border    = BORDER
        c.alignment = Alignment(horizontal="right", vertical="center")

        total_vals = [
            (8,  None,      "@",      "right"),
            (9,  total_cb,  MONEY_FMT,"right"),
            (10, None,      "@",      "right"),
            (11, None,      "@",      "right"),
            (12, total_mv,  MONEY_FMT,"right"),
            (13, total_ugl, MONEY_GL, "right"),
            (14, pct_ugl,   PCT_GL,   "right"),
            (15, total_rgl, MONEY_GL, "right"),
            (16, total_gl,  MONEY_GL, "right"),
            (17, pct_gl,    PCT_GL,   "right"),
            (18, None,      "@",      "right"),
        ]
        for col, val, fmt, ha in total_vals:
            _c(ws, row, col, val, font=BOLD_FONT, fill=TOTAL_FILL, fmt=fmt, halign=ha)

        # Fill merged section
        for col in range(1, 8):
            ws.cell(row, col).fill   = TOTAL_FILL
            ws.cell(row, col).border = BORDER

        ws.row_dimensions[row].height = 18
        return row + 1

    # ==================================================================
    # Sheet 2 — Issues
    # ==================================================================

    def _sheet_issues(self, ws_wb, issues: List[DataIssue]) -> None:
        ws = ws_wb.create_sheet("Issues")

        COLS = [
            ("Severity",   10, "center"),
            ("Source",     12, "center"),
            ("Date",       12, "center"),
            ("Symbol",      9, "center"),
            ("File",       24, "left"),
            ("Field",      18, "left"),
            ("Message",    55, "left"),
        ]
        for col, (lbl, width, _) in enumerate(COLS, 1):
            _c(ws, 1, col, lbl, font=HDR_FONT, fill=HDR_FILL, halign="center", wrap=True)
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.row_dimensions[1].height = 24

        if not issues:
            ws.merge_cells("A2:G2")
            c = ws.cell(2, 1)
            c.value     = "✓  No data quality issues found."
            c.font      = Font(name="Arial", size=10, color="375623")
            c.fill      = PatternFill("solid", start_color="E2EFDA")
            c.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[2].height = 20
            return

        for r, issue in enumerate(issues, 2):
            bg    = ERR_BG if issue.severity == "ERROR" else WARN_BG
            fill  = PatternFill("solid", start_color=bg)
            vals  = [
                issue.severity,
                issue.source,
                issue.record_date,
                issue.symbol,
                issue.source_file,
                issue.field,
                issue.message,
            ]
            fmts  = ["@", "@", DATE_FULL, "@", "@", "@", "@"]
            aligns= ["center", "center", "center", "center", "left", "left", "left"]
            for col, (v, fmt, ha) in enumerate(zip(vals, fmts, aligns), 1):
                _c(ws, r, col, v, font=BODY_FONT, fill=fill, fmt=fmt, halign=ha)
            ws.row_dimensions[r].height = 16

        ws.freeze_panes = "A2"

    # ==================================================================
    # Sheet 3 — Holdings History
    # ==================================================================

    def _sheet_holdings_history(
        self, wb, snapshots: List[HoldingSnapshot]
    ) -> None:
        ws = wb.create_sheet("Holdings History")

        COLS = [
            ("Date",          11, "center", DATE_FULL),
            ("Symbol",         8, "center", "@"),
            ("Type",          12, "center", "@"),
            ("Description",   28, "left",   "@"),
            ("Quantity",       9, "right",  QTY_FMT),
            ("Cost Basis ($)", 13, "right",  MONEY_FMT),
            ("Mkt Price ($)",  12, "right",  MONEY_FMT),
            ("Mkt Value ($)",  13, "right",  MONEY_FMT),
            ("Unrlzd G/L ($)", 13, "right",  MONEY_GL),
            ("Source File",   20, "left",   "@"),
        ]
        for col, (lbl, width, _, _) in enumerate(COLS, 1):
            _c(ws, 1, col, lbl, font=HDR_FONT, fill=HDR_FILL, halign="center", wrap=True)
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.row_dimensions[1].height = 24

        for r, snap in enumerate(
            sorted(snapshots, key=lambda s: (s.date, s.symbol or "")), 2
        ):
            fill = ALT_FILL if r % 2 == 0 else WHITE_FILL
            vals = [
                snap.date, snap.symbol, snap.asset_type, snap.description,
                snap.quantity, snap.cost_basis, snap.price,
                snap.market_value, snap.unrealized_gl, snap.source_file,
            ]
            for col, ((_, _, ha, fmt), v) in enumerate(zip(COLS, vals), 1):
                _c(ws, r, col, v, font=BODY_FONT, fill=fill, fmt=fmt, halign=ha)
            ws.row_dimensions[r].height = 15

        ws.freeze_panes = "A2"

    # ==================================================================
    # Sheet 4 — Transactions
    # ==================================================================

    def _sheet_transactions(
        self, wb, transactions: List[Transaction]
    ) -> None:
        ws = wb.create_sheet("Transactions")

        COLS = [
            ("Date",         11, "center", DATE_FULL),
            ("Symbol",        8, "center", "@"),
            ("Type",         16, "center", "@"),
            ("Raw Type",     20, "left",   "@"),
            ("Description",  32, "left",   "@"),
            ("Quantity",      9, "right",  QTY_FMT),
            ("Price ($)",    12, "right",  MONEY_FMT),
            ("Amount ($)",   13, "right",  MONEY_GL),
            ("Cost Basis ($)",13,"right",  MONEY_FMT),
            ("Source File",  20, "left",   "@"),
        ]
        for col, (lbl, width, _, _) in enumerate(COLS, 1):
            _c(ws, 1, col, lbl, font=HDR_FONT, fill=HDR_FILL, halign="center", wrap=True)
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.row_dimensions[1].height = 24

        if not transactions:
            ws.merge_cells("A2:J2")
            c = ws.cell(2, 1)
            c.value     = "(No transactions parsed — input may be snapshot-only)"
            c.font      = ITALIC
            c.alignment = Alignment(horizontal="center")
            return

        for r, txn in enumerate(transactions, 2):
            fill = ALT_FILL if r % 2 == 0 else WHITE_FILL
            vals = [
                txn.date, txn.symbol, txn.txn_type.value, txn.raw_type,
                txn.description, txn.quantity, txn.price, txn.amount,
                txn.cost_basis, txn.source_file,
            ]
            for col, ((_, _, ha, fmt), v) in enumerate(zip(COLS, vals), 1):
                _c(ws, r, col, v, font=BODY_FONT, fill=fill, fmt=fmt, halign=ha)
            ws.row_dimensions[r].height = 15

        ws.freeze_panes = "A2"

    # ==================================================================
    # Sheet 5 — Price History
    # ==================================================================

    def _sheet_price_history(
        self, wb, price_data: Dict[str, list]
    ) -> None:
        ws = wb.create_sheet("Price History")

        if not price_data:
            ws.cell(1, 1).value = "(Price history not fetched)"
            return

        # Sort symbols; put dates as rows
        symbols  = sorted(price_data.keys())
        all_dates = sorted(set(
            r["date"] for sym in symbols for r in price_data[sym]
        ))

        # Header row: Date | SYM1 | SYM2 | ...
        _c(ws, 1, 1, "Date", font=HDR_FONT, fill=HDR_FILL,
           halign="center", fmt=DATE_FULL)
        ws.column_dimensions["A"].width = 12

        for col, sym in enumerate(symbols, 2):
            _c(ws, 1, col, sym, font=HDR_FONT, fill=HDR_FILL, halign="center")
            ws.column_dimensions[get_column_letter(col)].width = 10

        ws.row_dimensions[1].height = 24

        # Build lookup: symbol → date → close
        lookup: Dict[str, Dict[date, float]] = {}
        for sym in symbols:
            lookup[sym] = {r["date"]: r["close"] for r in price_data[sym]}

        for r, d in enumerate(all_dates, 2):
            fill = ALT_FILL if r % 2 == 0 else WHITE_FILL
            _c(ws, r, 1, d, font=BODY_FONT, fill=fill,
               fmt=DATE_FULL, halign="center")
            for col, sym in enumerate(symbols, 2):
                val = lookup[sym].get(d)
                _c(ws, r, col, val, font=BODY_FONT, fill=fill,
                   fmt=MONEY_FMT, halign="right")
            ws.row_dimensions[r].height = 15

        ws.freeze_panes = "B2"


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _safe_sum(iterable):
    total = None
    for v in iterable:
        if v is not None:
            total = (total or 0.0) + v
    return total
