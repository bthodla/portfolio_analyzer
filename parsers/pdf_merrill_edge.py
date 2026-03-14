"""
portfolio_analyzer/parsers/pdf_merrill_edge.py
================================================
PDF parser for Merrill Edge annual / monthly brokerage statement PDFs.

Reuses the proven extraction logic from the Merrill Edge project's
extract_and_analyze.py, adapted to return the generic models used by
this application instead of writing directly to Excel.

Supported PDF layout
---------------------
  * One PDF per year (annual statements stacked newest-first inside the PDF)
  * Sections per monthly statement:
      - CMA® ACCOUNT assets-summary page  → portfolio totals
      - EQUITIES / EQUITIES (continued)   → equity holdings
      - MUTUAL FUNDS/CLOSED END FUNDS      → mutual fund holdings
      - DIVIDENDS/INTEREST INCOME TRANSACTIONS → dividend/interest records
  * Tax Reporting Statement (1099) pages embedded in some PDFs are skipped.

Configuration
--------------
input:
  format:    pdf
  frequency: annual    # or monthly
  directory: /path/to/pdfs
  profile:   merrill_edge
"""

import os
import re
import sys
from datetime import date, datetime
from typing import List, Tuple

from models import Transaction, HoldingSnapshot, TxnType
from .base_parser import BaseParser


# ---------------------------------------------------------------------------
# Constants / shared patterns (identical to extract_and_analyze.py)
# ---------------------------------------------------------------------------

MONTH_NAMES = {
    'January': 1, 'February': 2, 'March': 3, 'April': 4,
    'May': 5, 'June': 6, 'July': 7, 'August': 8,
    'September': 9, 'October': 10, 'November': 11, 'December': 12,
}

DATE_RE = re.compile(
    r'(January|February|March|April|May|June|July|August|September|October|November|December)'
    r'\s+(\d{1,2}),\s+(20\d\d)'
)

_NUM       = r'(?:N/A|\([,\d]+\.\d+\)|[,\d]+\.\d+)'
_SHARES    = r'(\d+(?:,\d+)?\.0000)'
_NUM_INNER = _NUM[3:-1]

_PAGE_HEADER_RE = re.compile(
    r'Account Number:\s*[\dA-Z]|'
    r'^Access Code:\s*\d|'
    r'^24-Hour Assistance|'
    r'^MR\s+[A-Z]+\s+.*AND\s|'
    r'^\+\+?$|'
    r'^\+\s*0\d+\s+\d+\s+of\s+\d+|'
    r'^\d{3}\s+(?:\d{4}\s+)?\d+\s+of\s+\d+$'
)

EQUITY_ROW_RE = re.compile(
    r'^(.*?)\s+([A-Z]{1,5})\s+' + _SHARES +
    r'\s+(' + _NUM_INNER + r')'
    r'\s+([,\d]+\.\d+)'
    r'\s+([,\d]+\.\d+)'
    r'\s+(' + _NUM_INNER + r')'
    r'(?:\s+(\d+))?'
    r'(?:\s+[A-Z][A-Z\s]+)?'
    r'\s*$'
)

TRANS_DATE_RE   = re.compile(r'^(\d{1,2})\s*/\s*(\d{1,2})\s+(.+)$')
TRANS_AMOUNT_RE = re.compile(r'([\d,]+\.\d{2})\s*$')


# ---------------------------------------------------------------------------
# Parsing helpers (identical to extract_and_analyze.py)
# ---------------------------------------------------------------------------

def _parse_date(s):
    m = DATE_RE.match(s.strip())
    if m:
        return date(int(m.group(3)), MONTH_NAMES[m.group(1)], int(m.group(2)))
    return None


def _parse_amount(s):
    if s is None:
        return None
    s = s.strip().replace('$', '').replace(',', '')
    if s in ('N/A', '-', '', 'N/C'):
        return None
    if s.startswith('(') and s.endswith(')'):
        try:
            return -float(s[1:-1])
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def _is_tax_page(text):
    if not text:
        return True
    first = text.split('\n')[0]
    return 'Account No.' in first and 'Taxpayer No.' in first


def _find_statement_starts(pages):
    starts = []
    seen_ends = set()
    for i, text in enumerate(pages):
        if _is_tax_page(text):
            continue
        if 'CMA\u00ae ACCOUNT' not in text and 'CMA® ACCOUNT' not in text:
            continue
        if 'Opening Value' not in text:
            continue
        m = re.search(
            r'((?:January|February|March|April|May|June|July|August|September|'
            r'October|November|December)\s+\d{1,2},\s+20\d\d)'
            r'\s*[-\u2013]\s*'
            r'((?:January|February|March|April|May|June|July|August|September|'
            r'October|November|December)\s+\d{1,2},\s+20\d\d)',
            text
        )
        if not m:
            continue
        period_start = _parse_date(m.group(1))
        period_end   = _parse_date(m.group(2))
        if not period_start or not period_end:
            continue
        key = (period_start, period_end)
        if key in seen_ends:
            continue
        seen_ends.add(key)
        starts.append((i, period_start, period_end))
    starts.sort(key=lambda x: x[2])
    return starts


def _parse_equity_rows(section_text):
    results = []
    lines   = section_text.split('\n')
    entries = []
    current = []
    for line in lines:
        stripped = line.strip()
        if stripped == '.':
            if current:
                entries.append(current)
                current = []
        elif stripped in ('', 'EQUITIES (continued)', 'EQUITIES',
                          'RESEARCH RATINGS', 'LONG PORTFOLIO'):
            pass
        elif stripped.startswith('CURRENT YIELD'):
            pass
        elif stripped.startswith('Total Estimated') or stripped.startswith('Description'):
            pass
        elif stripped.startswith('TOTAL YIELD') or stripped.startswith('Equity Cost Basis'):
            if current:
                entries.append(current)
                current = []
        elif stripped.startswith('Subtotal') or stripped.startswith('TOTAL '):
            if current:
                entries.append(current)
                current = []
        else:
            current.append(stripped)
    if current:
        entries.append(current)

    for entry_lines in entries:
        clean  = [l for l in entry_lines
                  if l and not l.startswith('CURRENT YIELD')
                  and not l.startswith('Equity Cost Basis')]
        if not clean:
            continue
        merged = ' '.join(clean)
        m = EQUITY_ROW_RE.match(merged)
        if not m:
            continue
        desc, sym, qty, cb, price, val, gl, _ = (
            m.group(1).strip(), m.group(2), m.group(3),
            m.group(4), m.group(5), m.group(6), m.group(7), m.group(8)
        )
        results.append({
            'description':  desc,
            'symbol':       sym,
            'quantity':     _parse_amount(qty.replace(',', '')),
            'cost_basis':   _parse_amount(cb),
            'market_price': _parse_amount(price),
            'market_value': _parse_amount(val),
            'gain_loss':    _parse_amount(gl),
        })
    return results


def _parse_mf_rows(section_text):
    results = []
    lines   = [l.strip() for l in section_text.split('\n')]
    for i, line in enumerate(lines):
        sym_m = re.search(r'SYMBOL:\s+([A-Z]{2,6})', line)
        if not sym_m:
            continue
        ticker = sym_m.group(1)
        data_line_idx = i - 1
        while data_line_idx >= 0 and (
            lines[data_line_idx].startswith('CURRENT YIELD') or
            not lines[data_line_idx]
        ):
            data_line_idx -= 1
        if data_line_idx < 0:
            continue
        data_line = lines[data_line_idx]
        num_pattern = re.compile(
            r'([\d,]+\.\d{4})'
            r'\s+([,\d]+\.\d+)'
            r'\s+([,\d]+\.\d+)'
            r'\s+([,\d]+\.\d+)'
            r'\s+(' + _NUM_INNER + r')'
        )
        nm = num_pattern.search(data_line)
        if not nm:
            continue
        name_partial = data_line[:nm.start()].strip()
        name_rest    = re.split(r'CURRENT YIELD|SYMBOL:', line)[0].strip()
        full_name    = (name_partial + ' ' + name_rest).strip()
        results.append({
            'description':  full_name,
            'symbol':       ticker,
            'quantity':     _parse_amount(nm.group(1).replace(',', '')),
            'cost_basis':   _parse_amount(nm.group(2)),
            'market_price': _parse_amount(nm.group(3)),
            'market_value': _parse_amount(nm.group(4)),
            'gain_loss':    _parse_amount(nm.group(5)),
        })
    return results


def _parse_transactions(trans_text, period_end):
    """Extract dividend / interest transactions from statement text."""
    results       = []
    lines         = [l.strip() for l in trans_text.split('\n')]
    current_type  = None
    year          = period_end.year

    for line in lines:
        if not line:
            continue
        if line in ('Taxable Interest', 'Taxable Dividends',
                    'Tax-Exempt Interest', 'Tax-Exempt Dividends'):
            current_type = line
            continue
        if any(line.startswith(kw) for kw in (
            'Subtotal', 'NET TOTAL', 'Date ', 'Income', 'Year To Date',
            '»', 'Reinvestment Program', 'Reinvestment Share',
            'AGENT REINV', 'Long-term', 'The long-term', 'SHORT TERM',
        )):
            continue
        m = TRANS_DATE_RE.match(line)
        if not m:
            continue
        month = int(m.group(1))
        day   = int(m.group(2))
        rest  = m.group(3)
        am    = TRANS_AMOUNT_RE.search(rest)
        if not am:
            continue
        amount   = _parse_amount(am.group(1))
        desc_raw = rest[:am.start()].strip()
        desc     = re.sub(
            r'\s+(Bank Interest|Dividend|Reinvestment Program|Reinvestment Share\(s\)).*',
            '', desc_raw
        ).strip()
        try:
            txn_date = date(year, month, day)
            if month > period_end.month and period_end.month < 3:
                txn_date = date(year - 1, month, day)
        except ValueError:
            continue
        results.append({
            'date':        txn_date,
            'description': desc,
            'type':        current_type or 'Income',
            'amount':      amount,
        })
    return results


def _parse_statement(pages_text, period_start, period_end):
    equity_text = ''
    mf_text     = ''
    trans_text  = ''
    in_equity = in_mf = in_trans = False

    for text in pages_text:
        lines = text.split('\n')
        for line in lines:
            stripped = line.strip()
            if 'YOUR CMA ASSETS' in stripped or 'ITEMS FOR ATTENTION' in stripped:
                in_equity = in_mf = in_trans = False
            if stripped.startswith('EQUITIES'):
                in_equity, in_mf, in_trans = True, False, False
                continue
            if 'MUTUAL FUNDS/CLOSED END FUNDS' in stripped:
                in_mf, in_equity, in_trans = True, False, False
                continue
            if 'RESEARCH RATINGS' in stripped:
                in_equity = False
            if 'LONG PORTFOLIO' in stripped:
                in_equity = in_mf = False
            if 'DIVIDENDS/INTEREST INCOME TRANSACTIONS' in stripped:
                in_trans, in_equity, in_mf = True, False, False
                continue
            if in_trans and any(stripped.startswith(kw) for kw in (
                'REALIZED GAINS', 'YOUR CMA MONEY ACCOUNT', 'SECURITY TRANSACTIONS',
                'CASH/OTHER', 'OPEN ORDERS', 'FUNDAMENTAL EQUITY',
            )):
                in_trans = False
            if _PAGE_HEADER_RE.search(stripped):
                continue
            if in_equity and 'EQUITIES' not in stripped:
                equity_text += line + '\n'
            if in_mf:
                mf_text += line + '\n'
            if in_trans:
                trans_text += line + '\n'

    equities     = _parse_equity_rows(equity_text)
    mf_holdings  = _parse_mf_rows(mf_text)
    transactions = _parse_transactions(trans_text, period_end)
    return equities, mf_holdings, transactions


# ---------------------------------------------------------------------------
# MerrillEdgePdfParser
# ---------------------------------------------------------------------------

class MerrillEdgePdfParser(BaseParser):
    """Parse Merrill Edge annual or monthly PDF statements."""

    def parse_all(self) -> Tuple[List[Transaction], List[HoldingSnapshot]]:
        try:
            import pdfplumber
        except ImportError:
            print("ERROR: pdfplumber not installed.  Run:  pip install pdfplumber")
            sys.exit(1)

        pdf_files = self._input_files(".pdf")
        if not pdf_files:
            print(f"  WARNING: No .pdf files found in {self.cfg['input']['directory']}")
            return [], []

        all_transactions: List[Transaction]     = []
        all_snapshots:    List[HoldingSnapshot] = []

        for pdf_path in pdf_files:
            fname = os.path.basename(pdf_path)
            print(f"  Parsing PDF: {fname}")
            try:
                txns, snaps = self._process_pdf(pdf_path, pdfplumber)
                all_transactions.extend(txns)
                all_snapshots.extend(snaps)
                print(f"    → {len(txns)} transactions, {len(snaps)} snapshots")
            except Exception as exc:
                print(f"  WARNING: Error parsing {fname}: {exc}")

        # Sort chronologically
        all_transactions.sort(key=lambda t: t.date)
        all_snapshots.sort(key=lambda s: s.date)
        return all_transactions, all_snapshots

    # ------------------------------------------------------------------

    def _process_pdf(self, pdf_path, pdfplumber):
        fname = os.path.basename(pdf_path)
        with pdfplumber.open(pdf_path) as pdf:
            pages_text = [p.extract_text() or '' for p in pdf.pages]

        starts = _find_statement_starts(pages_text)
        if not starts:
            print(f"    WARNING: No statements found in {fname}")
            return [], []

        page_count = len(pages_text)
        page_order = sorted(starts, key=lambda x: x[0])
        ranges     = []
        for j, (idx, ps, pe) in enumerate(page_order):
            end_idx = page_order[j + 1][0] if j + 1 < len(page_order) else page_count
            ranges.append((idx, end_idx, ps, pe))

        txns_out   = []
        snaps_out  = []

        for idx, end_idx, period_start, period_end in ranges:
            stmt_pages = [t for t in pages_text[idx:end_idx] if not _is_tax_page(t)]
            try:
                equities, mf_holdings, raw_txns = _parse_statement(
                    stmt_pages, period_start, period_end
                )
            except Exception as exc:
                print(f"    WARNING: Error parsing {period_start}–{period_end}: {exc}")
                continue

            stmt_date = period_end

            # Equity holdings → HoldingSnapshot records
            for eq in equities:
                snaps_out.append(HoldingSnapshot(
                    date          = stmt_date,
                    symbol        = eq['symbol'],
                    description   = eq['description'],
                    asset_type    = 'Equity',
                    quantity      = eq['quantity'],
                    cost_basis    = eq['cost_basis'],
                    price         = eq['market_price'],
                    market_value  = eq['market_value'],
                    unrealized_gl = eq['gain_loss'],
                    source_file   = fname,
                ))

            # Mutual fund holdings → HoldingSnapshot records
            for mf in mf_holdings:
                snaps_out.append(HoldingSnapshot(
                    date          = stmt_date,
                    symbol        = mf['symbol'],
                    description   = mf['description'],
                    asset_type    = 'Mutual Fund',
                    quantity      = mf['quantity'],
                    cost_basis    = mf['cost_basis'],
                    price         = mf['market_price'],
                    market_value  = mf['market_value'],
                    unrealized_gl = mf['gain_loss'],
                    source_file   = fname,
                ))

            # Dividend / interest transactions → Transaction records
            for rt in raw_txns:
                # Map Merrill Edge type labels to TxnType
                raw_type_lower = (rt['type'] or '').lower()
                if 'reinvest' in raw_type_lower:
                    txn_type = TxnType.REINVESTMENT
                elif 'dividend' in raw_type_lower:
                    txn_type = TxnType.DIVIDEND
                elif 'interest' in raw_type_lower:
                    txn_type = TxnType.DIVIDEND
                else:
                    txn_type = TxnType.DIVIDEND

                # Try to extract a symbol from the description (e.g. "AAPL DIVIDEND")
                sym_match = re.search(r'\b([A-Z]{1,5})\b', rt['description'])
                symbol = sym_match.group(1) if sym_match else None

                txns_out.append(Transaction(
                    date        = rt['date'],
                    symbol      = symbol,
                    description = rt['description'],
                    raw_type    = rt['type'] or '',
                    txn_type    = txn_type,
                    quantity    = None,
                    price       = None,
                    amount      = rt['amount'],    # positive = received
                    cost_basis  = None,
                    source_file = fname,
                ))

        return txns_out, snaps_out
