"""
HomeTruth Decision OS — Property Comparison Engine (v2)

Compares two property evaluations on 12 safety-focused dimensions.

Key design rule (item 47):
  The cheaper property is NOT automatically safer.
  A front-loaded payment schedule drains corpus early and may be more dangerous
  than a pricier property with a smoother cash-flow profile.
  Comparison is on worst-phase safety, not price.

Stateless and cloud-safe: runs two independent engine evaluations and diffs them.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from app.models.schemas.evaluation import (
    EvaluationComparisonRequest,
    EvaluationResult,
    PropertyComparisonSummary,
    VerdictEnum,
)


# ─────────────────────────────────────────────────────────────────────────────
# Verdict severity for comparison
# ─────────────────────────────────────────────────────────────────────────────

_VERDICT_RANK = {
    VerdictEnum.GOOD_TO_GO:      0,
    VerdictEnum.THINK_CAREFULLY: 1,
    VerdictEnum.RECONSIDER:      2,
}


def _safer_by_verdict(va: VerdictEnum, vb: VerdictEnum) -> str:
    """Return 'A', 'B', or 'Similar' based on verdict rank."""
    ra, rb = _VERDICT_RANK[va], _VERDICT_RANK[vb]
    if ra < rb:
        return "A"
    elif rb < ra:
        return "B"
    return "Similar"


def _winner(val_a: float, val_b: float, lower_is_better: bool = True) -> str:
    """Return 'A', 'B', or 'Similar' for a scalar metric."""
    if lower_is_better:
        if val_a < val_b * 0.97:
            return "A"
        if val_b < val_a * 0.97:
            return "B"
    else:
        if val_a > val_b * 1.03:
            return "A"
        if val_b > val_a * 1.03:
            return "B"
    return "Similar"


# ─────────────────────────────────────────────────────────────────────────────
# Build comparison summary
# ─────────────────────────────────────────────────────────────────────────────

def build_comparison(
    result_a: EvaluationResult,
    result_b: EvaluationResult,
) -> PropertyComparisonSummary:
    """
    Build a structured diff between two evaluation results.

    12 comparison dimensions:
      1.  Total Cash You Will Pay
      2.  Loan amount
      3.  Self-funded cash requirement
      4.  Peak monthly outflow
      5.  Lowest monthly surplus
      6.  Worst stress ratio
      7.  Worst stress month (earlier is worse for same severity)
      8.  Rent+EMI overlap risk (stress_duration_months)
      9.  Minimum emergency buffer (higher is better)
      10. Confidence level
      11. Final verdict
      12. Number of "Must Do" recommendations

    Returns:
        safer_property: "A" | "B" | "Similar"
        key_differences: list of human-readable diff lines
        metric_table: structured dict for UI rendering
    """
    ls_a = result_a.loan_summary or {}
    ls_b = result_b.loan_summary or {}

    # Derive self-funded requirement: total_cost - loan_principal
    self_funded_a = result_a.total_cost - ls_a.get("principal", 0)
    self_funded_b = result_b.total_cost - ls_b.get("principal", 0)

    min_buffer_a = ls_a.get("emergency_buffer_remaining_months", 0)
    min_buffer_b = ls_b.get("emergency_buffer_remaining_months", 0)

    must_do_a = sum(1 for r in result_a.recommendations_ranked if r.get("priority") == "Must Do")
    must_do_b = sum(1 for r in result_b.recommendations_ranked if r.get("priority") == "Must Do")

    # ── Metric table ─────────────────────────────────────────────────────────
    def _fmt(val: float) -> str:
        return f"₹{val:,.0f}"

    metric_table: Dict[str, Dict[str, Any]] = {
        "total_cost": {
            "label": "Total Cash You Will Pay",
            "a": _fmt(result_a.total_cost),
            "b": _fmt(result_b.total_cost),
            "winner": _winner(result_a.total_cost, result_b.total_cost),
            "note": "Lower total cash commitment is generally better.",
        },
        "loan_principal": {
            "label": "Loan Required",
            "a": _fmt(ls_a.get("principal", 0)),
            "b": _fmt(ls_b.get("principal", 0)),
            "winner": _winner(ls_a.get("principal", 0), ls_b.get("principal", 0)),
            "note": "Lower loan = lower EMI and interest burden.",
        },
        "self_funded": {
            "label": "Self-Funded Cash Requirement",
            "a": _fmt(self_funded_a),
            "b": _fmt(self_funded_b),
            "winner": _winner(self_funded_a, self_funded_b),
            "note": "Less self-funding needed = less corpus drain.",
        },
        "peak_outflow": {
            "label": "Peak Monthly Outflow",
            "a": _fmt(result_a.monthly_outflow_peak),
            "b": _fmt(result_b.monthly_outflow_peak),
            "winner": _winner(result_a.monthly_outflow_peak, result_b.monthly_outflow_peak),
            "note": "Peak outflow determines worst-month cash stress.",
        },
        "worst_surplus": {
            "label": "Lowest Monthly Surplus",
            "a": _fmt(result_a.worst_surplus),
            "b": _fmt(result_b.worst_surplus),
            "winner": _winner(result_a.worst_surplus, result_b.worst_surplus, lower_is_better=False),
            "note": "Higher surplus at worst phase = more breathing room.",
        },
        "worst_stress_ratio": {
            "label": "Worst Stress Ratio",
            "a": f"{result_a.worst_stress_ratio:.0%}",
            "b": f"{result_b.worst_stress_ratio:.0%}",
            "winner": _winner(result_a.worst_stress_ratio, result_b.worst_stress_ratio),
            "note": "Lower stress ratio = more comfortable cash flow.",
        },
        "stress_duration": {
            "label": "Months Under Stress (>90%)",
            "a": str(result_a.stress_duration_months),
            "b": str(result_b.stress_duration_months),
            "winner": _winner(result_a.stress_duration_months, result_b.stress_duration_months),
            "note": "Fewer stressed months = less sustained risk.",
        },
        "min_buffer": {
            "label": "Minimum Emergency Buffer",
            "a": f"{min_buffer_a:.1f} months",
            "b": f"{min_buffer_b:.1f} months",
            "winner": _winner(min_buffer_a, min_buffer_b, lower_is_better=False),
            "note": "Higher buffer = safer through unexpected shocks.",
        },
        "confidence": {
            "label": "Confidence Level",
            "a": result_a.confidence_level,
            "b": result_b.confidence_level,
            "winner": (
                "A" if result_a.confidence_level == "High" and result_b.confidence_level != "High"
                else ("B" if result_b.confidence_level == "High" and result_a.confidence_level != "High"
                      else "Similar")
            ),
            "note": "Higher confidence = fewer uncertain assumptions.",
        },
        "verdict": {
            "label": "Final Verdict",
            "a": result_a.verdict,
            "b": result_b.verdict,
            "winner": _safer_by_verdict(result_a.verdict, result_b.verdict),
            "note": "Better verdict reflects overall cash-flow safety.",
        },
        "must_do_recs": {
            "label": "Must-Do Recommendations",
            "a": str(must_do_a),
            "b": str(must_do_b),
            "winner": _winner(must_do_a, must_do_b),
            "note": "Fewer must-do items = less corrective action needed.",
        },
    }

    # ── Determine overall safer property ─────────────────────────────────────
    # Primary: verdict comparison
    safer = _safer_by_verdict(result_a.verdict, result_b.verdict)

    if safer == "Similar":
        # Secondary: worst stress ratio
        safer = _winner(result_a.worst_stress_ratio, result_b.worst_stress_ratio)
    if safer == "Similar":
        # Tertiary: minimum buffer
        safer = _winner(min_buffer_a, min_buffer_b, lower_is_better=False)
    if safer == "Similar":
        # Quaternary: peak outflow
        safer = _winner(result_a.monthly_outflow_peak, result_b.monthly_outflow_peak)

    # ── Human-readable diff lines ─────────────────────────────────────────────
    diffs: List[str] = []

    if result_a.total_cost != result_b.total_cost:
        diff_cost = abs(result_a.total_cost - result_b.total_cost)
        cheaper = "A" if result_a.total_cost < result_b.total_cost else "B"
        diffs.append(
            f"Property {cheaper} costs ₹{diff_cost:,.0f} less overall — "
            f"but safety depends on cash-flow profile, not just price."
        )

    if result_a.verdict != result_b.verdict:
        diffs.append(
            f"Verdicts differ: Property A is '{result_a.verdict}', Property B is '{result_b.verdict}'."
        )

    stress_diff = abs(result_a.worst_stress_ratio - result_b.worst_stress_ratio)
    if stress_diff > 0.05:
        better = "A" if result_a.worst_stress_ratio < result_b.worst_stress_ratio else "B"
        diffs.append(
            f"Property {better} has a {stress_diff:.0%} lower peak stress ratio — "
            f"meaningfully better cash-flow comfort."
        )

    surplus_diff = abs(result_a.worst_surplus - result_b.worst_surplus)
    if surplus_diff > 5000:
        better = "A" if result_a.worst_surplus > result_b.worst_surplus else "B"
        diffs.append(
            f"Property {better} leaves ₹{surplus_diff:,.0f} more surplus in the worst month."
        )

    buffer_diff = abs(min_buffer_a - min_buffer_b)
    if buffer_diff > 1.0:
        better = "A" if min_buffer_a > min_buffer_b else "B"
        diffs.append(
            f"Property {better} maintains a {buffer_diff:.1f} months higher emergency buffer at worst milestone."
        )

    if not diffs:
        diffs.append("Both properties show similar affordability and safety profiles.")

    # Add a summary note
    if safer == "Similar":
        diffs.append(
            "Overall, both properties are similarly risky/safe for your financial profile. "
            "Choose based on other factors (location, builder, amenities)."
        )
    else:
        diffs.append(
            f"Property {safer} is the safer choice for your current cash-flow profile."
        )

    return PropertyComparisonSummary(
        safer_property=safer,
        key_differences=diffs,
        metric_table=metric_table,
    )
