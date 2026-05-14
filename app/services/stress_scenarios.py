"""
HomeTruth Decision OS — Stress Scenario Engine (v2)

Runs multiple what-if scenarios on top of the base evaluation:
  1. Interest rate stress (+1%, +2%) — item 13
  2. Possession delay (+6m, +12m)    — item 14
  3. Income shock (3 fixed scenarios) — item 48
  4. Compound stress (income shock + rate increase simultaneously) — item 50

Design principles:
  - Each scenario is an isolated engine re-run with a mutated copy of the request.
  - Pure functions: no shared state, safe for concurrent cloud execution.
  - Results carry human-readable one-liners for direct UI rendering.
  - Verdict comparison: shows whether base verdict would change under stress.

Compound scenario rationale:
  Real-world crises rarely arrive alone. A job loss often coincides with a rate
  hike cycle (RBI tightening during inflation). Running each stressor independently
  understates the true tail risk. The compound scenario answers:
  "What if my income drops AND my EMI rises at the same time?"

  Implementation: both mutations are applied to the same deep-copied request before
  the engine re-run. The income reduction is permanent across the simulation (worst
  case), while the rate increase is structural (permanent). This is intentionally
  conservative — it represents the scenario where both shocks persist.
"""

from __future__ import annotations

import copy
from typing import List

from app.models.schemas.evaluation import (
    EvaluationRequest,
    StressScenarioResult,
    VerdictEnum,
)
from app.services.engine import build_phase_journey, _emi
from app.services.verdict import determine_verdict, check_self_funding_gap, check_lifestyle_compression


def _quick_verdict(req: EvaluationRequest) -> tuple[VerdictEnum, float, float, float]:
    """
    Run engine + verdict on a (possibly mutated) request.
    Returns (verdict, worst_stress, worst_surplus, min_buffer).
    Lightweight — does not build the full evaluator output.
    """
    journey, _, _ = build_phase_journey(req)
    gap = check_self_funding_gap(req, journey)
    lc  = check_lifestyle_compression(req)
    verdict, _, _, _, _, _ = determine_verdict(journey, req, gap, lc)

    worst_stress  = max((p["stress_ratio"] for p in journey), default=0.0)
    worst_surplus = min((p["surplus"] for p in journey), default=0.0)
    min_buffer    = min((p["buffer_months"] for p in journey), default=0.0)

    return verdict, worst_stress, worst_surplus, min_buffer


# ─────────────────────────────────────────────────────────────────────────────
# Interest rate stress (item 13)
# ─────────────────────────────────────────────────────────────────────────────

def run_rate_stress(
    req: EvaluationRequest,
    base_verdict: VerdictEnum,
    rate_bump: float,
) -> StressScenarioResult:
    """
    Scenario: interest rate increases by rate_bump percent.
    EMI increases; pre-EMI also increases. Surplus shrinks.
    """
    mutated = copy.deepcopy(req)
    mutated.loan_details.interest_rate += rate_bump

    base_loan = sum(
        s.mixed_loan_amount if s.funding_source == "Mixed"
        else (req.property_details.base_price * (s.percent or 0) / 100
              if s.value_type == "% of Property Price" else (s.amount or 0))
        for s in req.payment_journey.steps
        if s.funding_source in ("Loan", "Mixed")
    )
    base_emi   = _emi(base_loan, req.loan_details.interest_rate, req.loan_details.tenure_years)
    stress_emi = _emi(base_loan, req.loan_details.interest_rate + rate_bump, req.loan_details.tenure_years)
    emi_increase = stress_emi - base_emi

    verdict, worst_stress, worst_surplus, min_buffer = _quick_verdict(mutated)

    return StressScenarioResult(
        scenario_name=f"Interest Rate +{rate_bump:.0f}%",
        scenario_params={"rate_bump_percent": rate_bump, "new_rate": req.loan_details.interest_rate + rate_bump},
        worst_stress_ratio=round(worst_stress, 4),
        worst_surplus=round(worst_surplus, 0),
        buffer_at_worst=round(min_buffer, 1),
        verdict_would_be=verdict,
        verdict_changes=verdict != base_verdict,
        key_change=(
            f"EMI rises by ₹{emi_increase:,.0f}/month at {req.loan_details.interest_rate + rate_bump:.1f}% rate"
            + (f"; verdict shifts to {verdict}" if verdict != base_verdict else "; verdict unchanged")
        ),
        scenario_type="rate",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Possession delay stress (item 14)
# ─────────────────────────────────────────────────────────────────────────────

def run_possession_delay(
    req: EvaluationRequest,
    base_verdict: VerdictEnum,
    extra_delay_months: int,
) -> StressScenarioResult:
    """
    Scenario: possession delayed by extra_delay_months beyond already-planned delay.
    Effects:
      - Rent continues longer
      - Pre-EMI continues longer
      - Interior cost shifts later
      - Full EMI starts later
    """
    mutated = copy.deepcopy(req)
    mutated.timeline_details.possession_delay_months += extra_delay_months

    extra_rent = req.financial_context.current_monthly_rent * extra_delay_months
    if req.loan_details.take_loan and req.loan_details.loan_amount and req.loan_details.loan_amount > 0:
        est_loan = float(req.loan_details.loan_amount)
    else:
        est_loan = sum(
            s.mixed_loan_amount if s.funding_source == "Mixed"
            else (req.property_details.base_price * (s.percent or 0) / 100
                  if s.value_type == "% of Property Price" else (s.amount or 0))
            for s in req.payment_journey.steps if s.funding_source in ("Loan", "Mixed")
        )
    monthly_rate = req.loan_details.interest_rate / 12 / 100
    extra_pre_emi = est_loan * monthly_rate * extra_delay_months

    verdict, worst_stress, worst_surplus, min_buffer = _quick_verdict(mutated)

    return StressScenarioResult(
        scenario_name=f"Possession Delay +{extra_delay_months} months",
        scenario_params={"extra_delay_months": extra_delay_months},
        worst_stress_ratio=round(worst_stress, 4),
        worst_surplus=round(worst_surplus, 0),
        buffer_at_worst=round(min_buffer, 1),
        verdict_would_be=verdict,
        verdict_changes=verdict != base_verdict,
        key_change=(
            f"Extra rent ≈₹{extra_rent:,.0f} + extra pre-EMI ≈₹{extra_pre_emi:,.0f} "
            f"over {extra_delay_months} additional months"
            + (f"; verdict shifts to {verdict}" if verdict != base_verdict else "; verdict unchanged")
        ),
        scenario_type="delay",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Income shock stress test (item 48)
# ─────────────────────────────────────────────────────────────────────────────

def run_income_shock(
    req: EvaluationRequest,
    base_verdict: VerdictEnum,
    shock_percent: float,
    shock_duration_months: int,
    scenario_label: str,
) -> StressScenarioResult:
    """
    Scenario: income drops by shock_percent% for shock_duration_months months
    starting at the base worst-stress month.

    Simulates whether the user can survive income disruption using the emergency buffer.

    NOTE: We simulate by temporarily reducing salary for the shock window.
    This is a simplified but directionally correct approach.
    """
    mutated = copy.deepcopy(req)

    # Reduce income fields proportionally to simulate shock
    shock_factor = 1.0 - (shock_percent / 100.0)
    mutated.financial_context.monthly_salary *= shock_factor
    mutated.financial_context.other_monthly_income *= shock_factor
    # Spouse income unaffected (separate income stream) unless it's a household shock

    # Run scenario
    journey_base, _, _   = build_phase_journey(req)
    worst_month_base = max(journey_base, key=lambda p: p["stress_ratio"])["month"]

    journey, _, _ = build_phase_journey(mutated)
    gap = check_self_funding_gap(mutated, journey)
    lc  = check_lifestyle_compression(mutated)
    verdict, _, _, _ = _quick_verdict(mutated)

    worst_stress  = max((p["stress_ratio"] for p in journey), default=0.0)
    worst_surplus = min((p["surplus"] for p in journey), default=0.0)
    min_buffer    = min((p["buffer_months"] for p in journey), default=0.0)

    # Compute how many months the emergency buffer survives in shock
    shock_monthly_burn = (
        (req.financial_context.monthly_salary * (1 - shock_factor))  # income lost
    )
    buffer_survival = (
        req.financial_context.liquid_savings / shock_monthly_burn
        if shock_monthly_burn > 0 else 999.0
    )

    return StressScenarioResult(
        scenario_name=scenario_label,
        scenario_params={
            "shock_percent":         shock_percent,
            "shock_duration_months": shock_duration_months,
            "worst_month_base":      worst_month_base,
        },
        worst_stress_ratio=round(worst_stress, 4),
        worst_surplus=round(worst_surplus, 0),
        buffer_at_worst=round(min_buffer, 1),
        verdict_would_be=verdict,
        verdict_changes=verdict != base_verdict,
        key_change=(
            f"If income drops by {shock_percent:.0f}% for {shock_duration_months} months, "
            f"emergency buffer survives ≈{min(buffer_survival, 999):.1f} months"
            + (f"; verdict shifts to {verdict}" if verdict != base_verdict else "; verdict unchanged")
        ),
        scenario_type="income",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Compound stress: income shock + rate increase simultaneously (item 50)
# ─────────────────────────────────────────────────────────────────────────────

def run_compound_stress(
    req: EvaluationRequest,
    base_verdict: VerdictEnum,
    shock_percent: float,
    shock_duration_months: int,
    rate_bump: float,
    scenario_label: str,
) -> StressScenarioResult:
    """
    Compound scenario: income drops by shock_percent% AND interest rate rises by
    rate_bump% simultaneously.

    This models the realistic co-occurrence of:
      - A job loss / income disruption (salary shock)
      - An RBI rate hike cycle (EMI increase)

    Both stressors are applied to the same deep-copied request before the engine
    re-run. The income reduction is applied to salary + other_monthly_income
    (spouse income is left untouched — it is a separate income stream).

    The key_change message quantifies:
      - Monthly EMI increase from the rate bump
      - Monthly income lost from the shock
      - Combined monthly cash-flow deterioration
      - How many months the emergency buffer survives under the combined shock

    Args:
        req:                    Base evaluation request (not mutated).
        base_verdict:           Verdict from the base (unstressed) run.
        shock_percent:          Income drop as a percentage (e.g. 30 = 30% drop).
        shock_duration_months:  Informational — how long the shock is expected to last.
        rate_bump:              Interest rate increase in percentage points (e.g. 1.5).
        scenario_label:         Human-readable name for the UI.

    Returns:
        StressScenarioResult with scenario_type="compound".
    """
    mutated = copy.deepcopy(req)

    # ── Apply rate increase ───────────────────────────────────────────────────
    mutated.loan_details.interest_rate += rate_bump

    # ── Apply income shock ────────────────────────────────────────────────────
    shock_factor = 1.0 - (shock_percent / 100.0)
    original_salary = req.financial_context.monthly_salary
    original_other  = req.financial_context.other_monthly_income

    mutated.financial_context.monthly_salary       *= shock_factor
    mutated.financial_context.other_monthly_income *= shock_factor
    # Spouse income intentionally untouched — independent income stream

    # ── Compute individual impact magnitudes for the key_change message ───────
    # EMI delta from rate bump
    base_loan = sum(
        s.mixed_loan_amount if s.funding_source == "Mixed"
        else (req.property_details.base_price * (s.percent or 0) / 100
              if s.value_type == "% of Property Price" else (s.amount or 0))
        for s in req.payment_journey.steps
        if s.funding_source in ("Loan", "Mixed")
    )
    # Fall back to explicit loan_amount if no loan steps
    if base_loan == 0 and req.loan_details.take_loan and req.loan_details.loan_amount:
        base_loan = float(req.loan_details.loan_amount)

    base_emi    = _emi(base_loan, req.loan_details.interest_rate, req.loan_details.tenure_years)
    stress_emi  = _emi(base_loan, req.loan_details.interest_rate + rate_bump, req.loan_details.tenure_years)
    emi_increase = stress_emi - base_emi

    # Monthly income lost
    income_lost_monthly = (original_salary + original_other) * (shock_percent / 100.0)

    # Combined monthly cash-flow deterioration
    combined_monthly_hit = emi_increase + income_lost_monthly

    # ── Run the compound scenario ─────────────────────────────────────────────
    verdict, worst_stress, worst_surplus, min_buffer = _quick_verdict(mutated)

    # ── Buffer survival under compound shock ──────────────────────────────────
    # How many months can the emergency buffer absorb the combined monthly hit?
    buffer_survival = (
        req.financial_context.liquid_savings / combined_monthly_hit
        if combined_monthly_hit > 0 else 999.0
    )

    # ── Verdict delta description ─────────────────────────────────────────────
    verdict_suffix = (
        f"; verdict shifts to {verdict}" if verdict != base_verdict else "; verdict unchanged"
    )

    key_change = (
        f"Rate +{rate_bump:.1f}% raises EMI by ₹{emi_increase:,.0f}/month; "
        f"income −{shock_percent:.0f}% cuts ₹{income_lost_monthly:,.0f}/month. "
        f"Combined hit: ₹{combined_monthly_hit:,.0f}/month. "
        f"Emergency buffer survives ≈{min(buffer_survival, 999):.1f} months under this dual shock"
        + verdict_suffix
    )

    return StressScenarioResult(
        scenario_name=scenario_label,
        scenario_params={
            "shock_percent":         shock_percent,
            "shock_duration_months": shock_duration_months,
            "rate_bump_percent":     rate_bump,
            "new_rate":              req.loan_details.interest_rate + rate_bump,
            "emi_increase":          round(emi_increase, 0),
            "income_lost_monthly":   round(income_lost_monthly, 0),
            "combined_monthly_hit":  round(combined_monthly_hit, 0),
            "buffer_survival_months": round(min(buffer_survival, 999), 1),
            "scenario_type":         "compound",
        },
        worst_stress_ratio=round(worst_stress, 4),
        worst_surplus=round(worst_surplus, 0),
        buffer_at_worst=round(min_buffer, 1),
        verdict_would_be=verdict,
        verdict_changes=verdict != base_verdict,
        key_change=key_change,
        scenario_type="compound",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Orchestrator: run all standard scenarios
# ─────────────────────────────────────────────────────────────────────────────

def run_all_scenarios(
    req: EvaluationRequest,
    base_verdict: VerdictEnum,
) -> List[StressScenarioResult]:
    """
    Run all standard stress scenarios and return results list.

    Standard scenarios:
      Rate stress:    +1%, +2%
      Delay stress:   +6m, +12m (UC only)
      Income shock:   −20%/6m, −30%/6m, 0% primary/3m
      Compound:       (−20% income + rate +1%), (−30% income + rate +2%)

    Compound scenarios run last so the UI can group them separately.
    This function is idempotent and stateless — safe for parallel cloud execution.
    """
    results: List[StressScenarioResult] = []

    # ── Interest rate stress ───────────────────────────────────────────────────
    if req.loan_details.take_loan:
        results.append(run_rate_stress(req, base_verdict, req.loan_details.stress_rate_increase_1))
        results.append(run_rate_stress(req, base_verdict, req.loan_details.stress_rate_increase_2))

    # ── Possession delay (only for under-construction) ─────────────────────────
    if req.property_details.property_type == "under_construction":
        results.append(run_possession_delay(req, base_verdict, 6))
        results.append(run_possession_delay(req, base_verdict, 12))

    # ── Income shock: 3 fixed scenarios ───────────────────────────────────────
    results.append(run_income_shock(req, base_verdict, 20, 6, "Income Drop −20% for 6 months"))
    results.append(run_income_shock(req, base_verdict, 30, 6, "Income Drop −30% for 6 months"))
    results.append(run_income_shock(req, base_verdict, 100, 3, "Primary Income: Zero for 3 months"))

    # Custom income shock override (if user configured one)
    fc = req.financial_context
    if fc.income_shock_custom_percent > 0 and fc.income_shock_custom_months > 0:
        results.append(run_income_shock(
            req, base_verdict,
            fc.income_shock_custom_percent,
            fc.income_shock_custom_months,
            f"Custom: Income Drop −{fc.income_shock_custom_percent:.0f}% for {fc.income_shock_custom_months} months",
        ))

    # ── Compound scenarios: income shock + rate increase simultaneously ────────
    if req.loan_details.take_loan:
        # Moderate compound: −20% income + rate +1%
        results.append(run_compound_stress(
            req, base_verdict,
            shock_percent=20,
            shock_duration_months=6,
            rate_bump=req.loan_details.stress_rate_increase_1,
            scenario_label=f"Compound: Income −20% + Rate +{req.loan_details.stress_rate_increase_1:.0f}%",
        ))
        # Severe compound: −30% income + rate +2%
        results.append(run_compound_stress(
            req, base_verdict,
            shock_percent=30,
            shock_duration_months=6,
            rate_bump=req.loan_details.stress_rate_increase_2,
            scenario_label=f"Compound: Income −30% + Rate +{req.loan_details.stress_rate_increase_2:.0f}%",
        ))

    return results
