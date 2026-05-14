"""
HomeTruth Decision OS — Shared Utilities

Indian number formatting (lakh / crore notation) and paise ↔ rupee conversion.

Paise specification (BRD §paise):
  The BRD specifies monetary amounts as integers in paise (1 rupee = 100 paise).
  This avoids floating-point rounding errors for financial calculations.
  All public API inputs accept paise integers; the engine works in rupees (float).

  Conversion helpers:
    paise_to_inr(p)  → float rupees  (e.g. 130000000 paise → 1300000.0 ₹)
    inr_to_paise(r)  → int paise     (e.g. 1300000.0 ₹ → 130000000 paise)

Indian number formatting:
  fmt_inr(amount)          → "₹1.3 Cr"
  fmt_inr(amount, full=True) → "₹1.3 Cr (₹1,30,00,000)"
  fmt_inr_full(amount)     → "₹1,30,00,000"

  Thresholds:
    ≥ 1 Cr  (1,00,00,000) → X.XX Cr
    ≥ 1 L   (1,00,000)    → X.XX L
    < 1 L                 → Indian comma notation (e.g. ₹45,000)
"""

from __future__ import annotations

import math
from typing import Union


# ─────────────────────────────────────────────────────────────────────────────
# Paise ↔ Rupee conversion
# ─────────────────────────────────────────────────────────────────────────────

_PAISE_PER_RUPEE = 100


def paise_to_inr(paise: int) -> float:
    """
    Convert paise (integer) to rupees (float).

    Args:
        paise: Amount in paise. Must be a non-negative integer.

    Returns:
        Amount in rupees as a float.

    Examples:
        paise_to_inr(130000000)  → 1300000.0   (₹13 L)
        paise_to_inr(100)        → 1.0          (₹1)
        paise_to_inr(0)          → 0.0
    """
    if not isinstance(paise, (int, float)):
        raise TypeError(f"paise must be numeric, got {type(paise).__name__}")
    return float(paise) / _PAISE_PER_RUPEE


def inr_to_paise(rupees: Union[int, float]) -> int:
    """
    Convert rupees (float) to paise (integer), rounding to nearest paise.

    Args:
        rupees: Amount in rupees.

    Returns:
        Amount in paise as an integer.

    Examples:
        inr_to_paise(1300000.0)  → 130000000
        inr_to_paise(1.005)      → 101   (rounds to nearest paise)
    """
    return int(round(float(rupees) * _PAISE_PER_RUPEE))


# ─────────────────────────────────────────────────────────────────────────────
# Indian comma notation helper
# ─────────────────────────────────────────────────────────────────────────────

def _indian_comma(amount: float) -> str:
    """
    Format a number using Indian comma notation (groups of 2 after the first 3).

    Examples:
        _indian_comma(1300000)   → "13,00,000"
        _indian_comma(45000)     → "45,000"
        _indian_comma(1000)      → "1,000"
        _indian_comma(100)       → "100"
    """
    n = int(round(abs(amount)))
    s = str(n)
    if len(s) <= 3:
        return s
    # Last 3 digits, then groups of 2
    last3 = s[-3:]
    rest = s[:-3]
    # Insert commas every 2 digits from the right in `rest`
    parts = []
    while len(rest) > 2:
        parts.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        parts.append(rest)
    parts.reverse()
    return ",".join(parts) + "," + last3


# ─────────────────────────────────────────────────────────────────────────────
# Indian number formatting — lakh / crore
# ─────────────────────────────────────────────────────────────────────────────

_CRORE = 1_00_00_000   # 10,000,000
_LAKH  = 1_00_000      # 100,000


def fmt_inr(
    amount: Union[int, float],
    *,
    full: bool = False,
    decimals: int = 2,
) -> str:
    """
    Format a rupee amount in Indian lakh/crore short notation.

    Args:
        amount:   Amount in rupees (float or int).
        full:     If True, append full Indian comma notation in parentheses.
        decimals: Decimal places for Cr/L values (trailing zeros stripped).

    Returns:
        Formatted string with ₹ prefix.

    Examples:
        fmt_inr(1300000)              → "₹13 L"
        fmt_inr(13000000)             → "₹1.3 Cr"
        fmt_inr(13000000, full=True)  → "₹1.3 Cr (₹1,30,00,000)"
        fmt_inr(45000)                → "₹45,000"
        fmt_inr(-500000)              → "−₹5 L"
        fmt_inr(0)                    → "₹0"
    """
    if amount is None or (isinstance(amount, float) and math.isnan(amount)):
        return "₹—"

    sign = "−" if amount < 0 else ""
    abs_amount = abs(float(amount))

    if abs_amount == 0:
        return "₹0"

    if abs_amount >= _CRORE:
        value = abs_amount / _CRORE
        short = f"{sign}₹{_trim(value, decimals)} Cr"
    elif abs_amount >= _LAKH:
        value = abs_amount / _LAKH
        short = f"{sign}₹{_trim(value, decimals)} L"
    else:
        short = f"{sign}₹{_indian_comma(abs_amount)}"

    if full and abs_amount >= _LAKH:
        return f"{short} (₹{_indian_comma(abs_amount)})"
    return short


def _trim(value: float, decimals: int) -> str:
    """Format float to `decimals` places, stripping trailing zeros."""
    formatted = f"{value:.{decimals}f}"
    # Strip trailing zeros after decimal point
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted


def fmt_inr_full(amount: Union[int, float]) -> str:
    """
    Always return full Indian comma notation (no Cr/L shorthand).

    Examples:
        fmt_inr_full(13000000)  → "₹1,30,00,000"
        fmt_inr_full(45000)     → "₹45,000"
    """
    if amount is None:
        return "₹—"
    sign = "−" if amount < 0 else ""
    return f"{sign}₹{_indian_comma(abs(float(amount)))}"
