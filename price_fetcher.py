"""
portfolio_analyzer/price_fetcher.py
=====================================
Fetches historical monthly price data from Yahoo Finance for a list of tickers.

Approach
---------
Primary:  Yahoo Finance v8 JSON chart API
Fallback: Yahoo Finance v7 CSV download API (requires a crumb)

Limitations
-----------
* Delisted or private-company tickers (e.g. SKX after 2025 take-private) will
  return 404/406 errors.  These are caught gracefully and the symbol is added to
  the returned `failed` dict so the caller can note them in the Issues sheet.
* The script must be run locally — some network proxies block Yahoo Finance.
* Manual price overrides in config.yaml (manual_prices section) bypass the
  fetch entirely for those symbols.

Configuration
--------------
price_history:
  fetch_yahoo:  true
  start_date:   "2020-01-01"
  interval:     "1mo"
  timeout:      10
"""

import time
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

try:
    import requests
except ImportError:
    requests = None   # type: ignore


# ---------------------------------------------------------------------------
# PriceFetcher
# ---------------------------------------------------------------------------

class PriceFetcher:

    def __init__(self, cfg: dict):
        self.cfg         = cfg
        ph               = cfg.get("price_history", {})
        self.start_date  = ph.get("start_date",  "2020-01-01")
        self.interval    = ph.get("interval",    "1mo")
        self.timeout     = int(ph.get("timeout", 10))
        self.manual_px   = {
            k: v for k, v in cfg.get("manual_prices", {}).items()
            if v is not None
        }

    def fetch(
        self,
        symbols: List[str],
    ) -> Dict[str, List[dict]]:
        """
        Fetch monthly price history for each symbol.

        Returns a dict:  symbol → list of {"date": date, "close": float}
        Symbols that fail are silently skipped (caller should check for
        missing_price flag on Position objects).
        """
        if requests is None:
            print("  WARNING: 'requests' library not installed — skipping price fetch.")
            return {}

        price_data: Dict[str, List[dict]] = {}
        session    = _make_session()

        # Fetch crumb once for v7 fallback
        crumb = _get_crumb(session, self.timeout)

        start_ts = int(datetime.strptime(self.start_date, "%Y-%m-%d").timestamp())
        end_ts   = int(datetime.now().timestamp()) + 86400

        for sym in sorted(symbols):
            # Skip symbols with manual price overrides
            if sym in self.manual_px:
                price_data[sym] = [{
                    "date":  date.today(),
                    "close": self.manual_px[sym],
                }]
                print(f"  ✓ {sym:8s} [manual price: {self.manual_px[sym]:.2f}]")
                continue

            rows = self._fetch_one(session, sym, start_ts, end_ts, crumb)
            if rows:
                price_data[sym] = rows
                print(f"  ✓ {sym:8s}  {len(rows)} months")
            else:
                print(f"  ✗ {sym:8s}  No data (delisted or unavailable)")

            time.sleep(0.3)   # polite pacing

        return price_data

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _fetch_one(
        self,
        session:  "requests.Session",
        sym:      str,
        start_ts: int,
        end_ts:   int,
        crumb:    Optional[str],
    ) -> List[dict]:
        rows = self._fetch_v8(session, sym, start_ts, end_ts)
        if not rows:
            rows = self._fetch_v7(session, sym, start_ts, end_ts, crumb)
        return rows

    def _fetch_v8(
        self,
        session:  "requests.Session",
        sym:      str,
        start_ts: int,
        end_ts:   int,
    ) -> List[dict]:
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            url = (
                f"https://{host}/v8/finance/chart/{sym}"
                f"?period1={start_ts}&period2={end_ts}"
                f"&interval={self.interval}&events=history"
            )
            try:
                resp = session.get(url, timeout=self.timeout)
                if resp.status_code != 200:
                    continue
                data  = resp.json()
                chart = data.get("chart", {}).get("result", [{}])[0]
                timestamps = chart.get("timestamp", [])
                closes     = (chart.get("indicators", {})
                                   .get("quote", [{}])[0]
                                   .get("close", []))
                if not timestamps or not closes:
                    continue
                rows = []
                for ts, cl in zip(timestamps, closes):
                    if cl is None:
                        continue
                    rows.append({
                        "date":  datetime.utcfromtimestamp(ts).date(),
                        "close": round(float(cl), 4),
                    })
                if rows:
                    return rows
            except Exception:
                continue
        return []

    def _fetch_v7(
        self,
        session:  "requests.Session",
        sym:      str,
        start_ts: int,
        end_ts:   int,
        crumb:    Optional[str],
    ) -> List[dict]:
        url = (
            f"https://query1.finance.yahoo.com/v7/finance/download/{sym}"
            f"?period1={start_ts}&period2={end_ts}"
            f"&interval={self.interval}&events=history"
        )
        if crumb:
            url += f"&crumb={crumb}"
        try:
            resp = session.get(url, timeout=self.timeout)
            if resp.status_code != 200:
                return []
            lines = resp.text.strip().split("\n")
            if len(lines) < 2:
                return []
            rows = []
            for line in lines[1:]:          # skip header
                parts = line.split(",")
                if len(parts) < 5:
                    continue
                try:
                    d  = datetime.strptime(parts[0].strip(), "%Y-%m-%d").date()
                    cl = float(parts[4].strip())   # Adj Close
                    rows.append({"date": d, "close": round(cl, 4)})
                except (ValueError, IndexError):
                    continue
            return rows
        except Exception:
            return []


# ---------------------------------------------------------------------------
# Session / crumb helpers
# ---------------------------------------------------------------------------

_HEADERS = {
    "User-Agent":      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0.0.0 Safari/537.36",
    "Accept":          "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Referer":         "https://finance.yahoo.com/",
    "Origin":          "https://finance.yahoo.com",
}


def _make_session() -> "requests.Session":
    session = requests.Session()
    session.headers.update(_HEADERS)
    # Seed cookies
    try:
        session.get("https://finance.yahoo.com/", timeout=10)
    except Exception:
        pass
    return session


def _get_crumb(session: "requests.Session", timeout: int) -> Optional[str]:
    try:
        resp = session.get(
            "https://query1.finance.yahoo.com/v1/test/getcrumb",
            timeout=timeout,
        )
        if resp.status_code == 200 and resp.text.strip():
            return resp.text.strip()
    except Exception:
        pass
    return None
