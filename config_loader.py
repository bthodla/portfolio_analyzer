"""
portfolio_analyzer/config_loader.py
=====================================
Loads, validates, and provides defaults for the YAML configuration file.
"""

import os
import sys
from datetime import date
from typing import Any, Dict

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML not installed.  Run:  pip install pyyaml")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Default configuration values
# ---------------------------------------------------------------------------

DEFAULTS: Dict[str, Any] = {
    "account": {
        "name":   "Portfolio",
        "number": "",
        "owner":  "",
    },
    "input": {
        "format":    "pdf",       # "pdf" or "csv"
        "frequency": "annual",    # "annual" or "monthly"
        "directory": ".",
        "profile":   "merrill_edge",   # used when format=pdf
    },
    "output": {
        "file":        "Portfolio_Analysis.xlsx",
        "overwrite":   True,
    },
    "csv": {
        "columns": {
            "date":             "Date",
            "symbol":           "Symbol",
            "description":      "Description",
            "transaction_type": "Action",
            "quantity":         "Quantity",
            "price":            "Price",
            "amount":           "Amount",
            "cost_basis":       "Cost Basis",
        },
        "date_format": "%m/%d/%Y",
        "transaction_types": {
            "buy":          ["Buy", "Purchase"],
            "sell":         ["Sell"],
            "transfer_in":  ["Transfer In", "ACAT In"],
            "transfer_out": ["Transfer Out", "ACAT Out"],
            "dividend":     ["Dividend", "Cash Dividend", "Taxable Dividends", "Taxable Interest"],
            "reinvestment": ["Reinvest Shares", "Reinvestment", "Reinvest Dividend"],
            "fee":          ["Fee", "Commission", "Service Charge"],
        },
        "skip_rows_if_empty": ["date", "amount"],
    },
    "price_history": {
        "fetch_yahoo":  True,
        "start_date":   "2020-01-01",
        "interval":     "1mo",       # Yahoo Finance interval: 1mo, 1wk, 1d
        "timeout":      10,          # seconds per request
    },
    "manual_cost_basis":   {},     # symbol -> float
    "manual_prices":       {},     # symbol -> float (for delisted stocks)
    "analytics": {
        "xirr_max_iterations":  200,
        "xirr_tolerance":       1e-8,
        "xirr_guess":           0.10,
        "min_cost_for_xirr":    1.0,    # skip XIRR if effective cost < this
    },
}


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

def load_config(yaml_path: str) -> Dict[str, Any]:
    """Load and validate configuration from a YAML file.

    Unknown keys pass through unchanged so users can add custom annotations.
    Missing keys are filled in from DEFAULTS.
    """
    if not os.path.exists(yaml_path):
        raise FileNotFoundError(f"Config file not found: {yaml_path}")

    with open(yaml_path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    cfg = _deep_merge(DEFAULTS, raw)

    # --- Resolve paths relative to the config file's directory ---
    cfg_dir = os.path.dirname(os.path.abspath(yaml_path))
    cfg["_config_dir"] = cfg_dir

    input_dir = cfg["input"]["directory"]
    if not os.path.isabs(input_dir):
        cfg["input"]["directory"] = os.path.join(cfg_dir, input_dir)

    out_file = cfg["output"]["file"]
    if not os.path.isabs(out_file):
        cfg["output"]["file"] = os.path.join(cfg_dir, out_file)

    # --- Validate ---
    errors = _validate(cfg)
    if errors:
        for err in errors:
            print(f"  CONFIG ERROR: {err}")
        raise ValueError(f"{len(errors)} configuration error(s). See above.")

    return cfg


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override into base (override wins on conflicts)."""
    result = dict(base)
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = val
    return result


def _validate(cfg: dict) -> list:
    errors = []

    fmt = cfg["input"]["format"].lower()
    if fmt not in ("pdf", "csv"):
        errors.append(f"input.format must be 'pdf' or 'csv', got '{fmt}'")

    freq = cfg["input"]["frequency"].lower()
    if freq not in ("annual", "monthly"):
        errors.append(f"input.frequency must be 'annual' or 'monthly', got '{freq}'")

    in_dir = cfg["input"]["directory"]
    if not os.path.isdir(in_dir):
        errors.append(f"input.directory does not exist: {in_dir}")

    out_file = cfg["output"]["file"]
    out_dir = os.path.dirname(out_file)
    if out_dir and not os.path.isdir(out_dir):
        errors.append(f"output directory does not exist: {out_dir}")

    # Manual cost basis must be numeric
    for sym, val in cfg.get("manual_cost_basis", {}).items():
        if val is not None and not isinstance(val, (int, float)):
            errors.append(f"manual_cost_basis[{sym}] must be a number, got {val!r}")

    return errors


# ---------------------------------------------------------------------------
# Convenience accessors
# ---------------------------------------------------------------------------

def get_input_format(cfg: dict) -> str:
    return cfg["input"]["format"].lower()


def get_input_dir(cfg: dict) -> str:
    return cfg["input"]["directory"]


def get_output_file(cfg: dict) -> str:
    return cfg["output"]["file"]


def get_manual_cost_basis(cfg: dict) -> Dict[str, float]:
    return {k: v for k, v in cfg.get("manual_cost_basis", {}).items()
            if v is not None}


def get_manual_prices(cfg: dict) -> Dict[str, float]:
    return {k: v for k, v in cfg.get("manual_prices", {}).items()
            if v is not None}


def get_txn_type_map(cfg: dict) -> Dict[str, str]:
    """Return a flat mapping of raw type string (lower) -> TxnType enum name."""
    mapping = {}
    for enum_name, raw_values in cfg["csv"]["transaction_types"].items():
        for raw in raw_values:
            mapping[raw.lower()] = enum_name
    return mapping
