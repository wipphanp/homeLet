"""
HomeTruth Decision OS — Verdict Determination & Confidence Scoring (v2)

Design principles:
  - Verdict based on WORST phase, never on averages (core HomeTruth philosophy).
  - Thresholds are personalised by dependents, income stability, and purpose.
  - Consecutive stress detection: a single stamp-duty spike ≠ sustained stress.
  - Emotional tone: firm but never demotivating.
  - Stateless: safe for concurrent cloud execution.
"""

from __future__ import annotations

from typing import List, Dict, Any, Tuple

from app.models.schemas.evaluation import VerdictEnum, EvaluationRequest


# ─────────────────────────────────────────────────────────────────────────────
# Personalised stress thresholds (item 20)
# ─────────────────────────────────────────────────────────────────────────────

def _adjusted_thresholds(fc, purpose: str) -> Tuple[float, float]:
    """
    Compute personalised think/reconsider thresholds.

    Base:      think_carefully=0.90  |  reconsider=1.10
    Adjustments (cumulative):
      ≥2 dependents            → −0.05 on both  (families need more headroom)
      variable/uncertain income → −0.05 think, −0.10 reconsider
      investment/second_home    → −0.05 on both  (non-essential; stricter)
    """
    think = 0.90
    reconsider = 1.10

    if fc.num_dependents >= 2:
        think -= 0.05
        reconsider -= 0.05

    if fc.income_stability in ("variable", "uncertain"):
        think -= 0.05
        reconsider -= 0.10

    if purpose in ("investment", "second_home"):
        think -= 0.05
        reconsider -= 0.05

    # Floor at sensible minimums to prevent over-restriction
    return max(0.70, think), max(0.85, reconsider)


# ─────────────────────────────────────────────────────────────────────────────
# Consecutive stress detection (item 32)
# ─────────────────────────────────────────────────────────────────────────────

def _longest_consecutive_stress(
    journey: List[Dict[str, Any]],
    threshold: float,
    exclude_one_time_spikes: bool = True,
) -> int:
    """
    Count the longest run of consecutive months where stress_ratio > threshold.

    If exclude_one_time_spikes=True, months flagged as 'is_one_time_spike'
    (stamp duty, interiors, etc.) are skipped — they don't indicate sustained stress.
    """
    max_run = 0
    current_run = 0
    for p in journey:
        if exclude_one_time_spikes and p.get("is_one_time_spike", False):
            current_run = 0
            continue
        if p["stress_ratio"] > threshold:
            current_run += 1
            max_run = max(max_run, current_run)
        else:
            current_run = 0
    return max_run


def _count_stress_months(journey: List[Dict[str, Any]], threshold: float) -> int:
    return sum(1 for p in journey if p["stress_ratio"] > threshold)


# ─────────────────────────────────────────────────────────────────────────────
# Life event risk detection (item 21)
# ─────────────────────────────────────────────────────────────────────────────

def _life_event_risks(req: EvaluationRequest, worst_month: int) -> List[str]:
    """
    Flag planned expenses that fall within ±6 months of the worst stress month.
    These compound stress and must be called out explicitly.
    """
    warnings = []
    fc = req.financial_context

    expenses = fc.planned_expenses if fc.planned_expenses else (
        [type("E", (), {"amount": fc.planned_major_expense_amount,
                        "expected_month": fc.planned_major_expense_month,
                        "expense_type": fc.planned_major_expense_type})]
        if fc.planned_major_expense_amount > 0 else []
    )

    for exp in expenses:
        if abs(exp.expected_month - worst_month) <= 6 and exp.amount > 0:
            warnings.append(
                f"Your planned ₹{exp.amount:,.0f} {exp.expense_type} expense "
                f"(month {exp.expected_month}) falls within your tightest cash-flow period "
                f"(worst stress at month {worst_month})."
            )
    return warnings


# ─────────────────────────────────────────────────────────────────────────────
# Salary growth realism bands (item 29)
# ─────────────────────────────────────────────────────────────────────────────

def _salary_growth_band(pct: float) -> Tuple[str, str]:
    """
    Returns (band_name, warning_message).
    0–8%: normal. 8–15%: optimistic. 15–25%: aggressive. 25%+: unrealistic.
    """
    if pct <= 8:
        return "normal", ""
    elif pct <= 15:
        return "optimistic", (
            f"Salary growth of {pct:.0f}%/year is optimistic. "
            "Re-test at 8% to verify the plan holds."
        )
    elif pct <= 25:
        return "aggressive", (
            f"Salary growth of {pct:.0f}%/year is aggressive. "
            "This result depends heavily on sustained high growth. Show base case at 8%."
        )
    else:
        return "unrealistic", (
            f"Salary growth of {pct:.0f}%/year is unrealistic for most careers. "
            "Results at this growth rate should not be used for decision-making."
        )


# ─────────────────────────────────────────────────────────────────────────────
# Main verdict function
# ─────────────────────────────────────────────────────────────────────────────

def determine_verdict(
    journey: List[Dict[str, Any]],
    req: EvaluationRequest,
    self_funding_gap: float,
    lifestyle_compression: bool,
) -> Tuple[VerdictEnum, str, List[str], List[str], List[str], List[str]]:
    """
    Determine verdict from worst-phase metrics.

    Returns:
        (verdict, explanation, reasoning, risks, can_proceed_if, hard_gates)

    Verdict decision tree:
        RECONSIDER   → any hard structural failure (negative surplus, large gap, critical buffer)
        THINK_CAREFULLY → borderline but conditional (tight but fixable)
        GOOD_TO_GO   → passes all checks

    Tone rules (item 34):
        - Never say "Not affordable"
        - RECONSIDER: "Do not proceed in current form. To make this viable…"
        - THINK_CAREFULLY: "This is not impossible, but the plan becomes fragile during…"
        - GOOD_TO_GO: "This appears manageable. Proceed — but protect the decision…"
    """
    pd_det = req.property_details
    fc     = req.financial_context
    ld     = req.loan_details

    if not journey:
        return (
            VerdictEnum.RECONSIDER,
            "Insufficient data to evaluate.",
            [], ["No journey data."], [],
            ["Provide a complete payment schedule and financial inputs."],
        )

    # ── Key metrics ────────────────────────────────────────────────────────────
    think_thresh, reconsider_thresh = _adjusted_thresholds(fc, pd_det.purpose)

    # Separate recurring months from one-time spike months for accurate stress assessment
    recurring_phases = [p for p in journey if not p.get("is_one_time_spike", False)]

    worst_stress     = max(p["stress_ratio"] for p in journey)
    worst_surplus    = min(p["surplus"] for p in journey)
    min_buffer       = min(p["buffer_months"] for p in journey)
    worst_month      = max(journey, key=lambda p: p["stress_ratio"])["month"]

    # Consecutive sustained stress (excl. one-time spikes)
    consecutive_stress = _longest_consecutive_stress(journey, think_thresh)
    sustained = consecutive_stress > 3

    # Absolute surplus on recurring months (not one-time spike months)
    abs_surplus = min((p["surplus"] for p in recurring_phases), default=0.0)
    income_ref  = max(p["income"] for p in journey) or 1.0
    # Minimum safe surplus: 10% of income or ₹15,000 — whichever is higher
    min_safe_surplus = max(0.10 * income_ref, 15_000)

    reasoning:      List[str] = []
    risks:          List[str] = []
    can_proceed_if: List[str] = []
    hard_gates:     List[str] = []

    # ── Possession month ───────────────────────────────────────────────────────
    possession_m = (
        max(s.timing_months for s in req.payment_journey.steps)
        if req.payment_journey.steps else 24
    ) + req.timeline_details.possession_delay_months

    # ── RECONSIDER guards (hard structural failures) ───────────────────────────
    reconsider_flags: List[str] = []

    if worst_surplus < 0:
        reconsider_flags.append("negative_surplus")
        risks.append(
            f"Monthly cash flow goes negative (₹{abs(worst_surplus):,.0f} shortfall) "
            f"in the worst phase (month {worst_month})."
        )
        hard_gates.append(
            "Increase down payment or reduce loan so no month produces a negative surplus."
        )

    if self_funding_gap > 0:
        gap_pct = (self_funding_gap / max(1.0, fc.liquid_savings)) * 100
        if gap_pct > 20:
            reconsider_flags.append("large_self_funding_gap")
            risks.append(
                f"Your corpus is short by ₹{self_funding_gap:,.0f} "
                f"({gap_pct:.0f}% of current savings) to cover planned self-funded tranches."
            )
            hard_gates.append(
                f"Secure ₹{self_funding_gap:,.0f} in liquid funds before booking."
            )

    if min_buffer < 1.0:
        reconsider_flags.append("critical_buffer")
        risks.append(
            "Emergency buffer falls below 1 month at a key payment milestone — dangerously low."
        )
        hard_gates.append(
            "Maintain at least 3 months emergency buffer after every major self-funded payment."
        )

    if sustained and worst_stress > reconsider_thresh:
        reconsider_flags.append("sustained_high_stress")
        risks.append(
            f"Stress ratio exceeds {reconsider_thresh:.0%} for {consecutive_stress} consecutive months — "
            f"sustained financial strain."
        )
        hard_gates.append(
            "Restructure loan amount, payment schedule, or choose a lower-ticket property."
        )

    # Existing EMI overload check (before even adding home loan)
    total_existing_emi = sum(e.emi_amount for e in fc.existing_emi_list) if fc.existing_emi_list else fc.existing_emis
    total_income = fc.monthly_salary + fc.other_monthly_income
    if total_existing_emi > 0.50 * total_income:
        reconsider_flags.append("existing_emi_overload")
        risks.append(
            "Existing EMIs already consume more than 50% of income before adding home loan."
        )
        hard_gates.append(
            "Close existing high-EMI obligations before proceeding with home purchase."
        )

    # ── THINK CAREFULLY guards (conditional — fixable) ─────────────────────────
    think_flags: List[str] = []

    if think_thresh <= worst_stress <= reconsider_thresh and not reconsider_flags:
        think_flags.append("high_stress")
        risks.append(
            f"Peak stress ratio is {worst_stress:.0%} — tight but potentially manageable "
            f"(your threshold: {think_thresh:.0%} based on your profile)."
        )
        can_proceed_if.append(
            f"Reduce peak outflow-to-income ratio below {think_thresh:.0%} — "
            "consider reducing EMI, deferring interiors, or reducing rent overlap."
        )

    if 1.0 <= min_buffer < 3.0 and "critical_buffer" not in reconsider_flags:
        think_flags.append("low_buffer")
        risks.append(
            f"Emergency buffer dips to {min_buffer:.1f} months — below the 3-month comfort zone."
        )
        can_proceed_if.append(
            "Maintain minimum 3 months emergency buffer at all key payment milestones."
        )

    growth_band, growth_warn = _salary_growth_band(fc.salary_growth_percent)
    if growth_band in ("optimistic", "aggressive") and worst_stress > think_thresh:
        think_flags.append("growth_dependent")
        risks.append(
            f"Affordability depends on {fc.salary_growth_percent:.0f}%/year salary growth. "
            "Plan may fail at lower growth."
        )
        can_proceed_if.append("Verify this plan still works at 8% salary growth.")

    if fc.rent_overlap_months > 3 and worst_stress > think_thresh:
        think_flags.append("rent_overlap_risk")
        risks.append(
            f"Rent+EMI overlap for {fc.rent_overlap_months} months is a high-stress combination."
        )
        can_proceed_if.append(
            f"Limit rent overlap to 2 months by planning interiors and shifting early."
        )

    if 0 < self_funding_gap <= 0.20 * fc.liquid_savings and "large_self_funding_gap" not in reconsider_flags:
        think_flags.append("small_funding_gap")
        risks.append(
            f"Future self-funded tranche has a ₹{self_funding_gap:,.0f} gap — manageable but needs action."
        )
        can_proceed_if.append(
            f"Secure ₹{self_funding_gap:,.0f} through bonus or FD before the tranche is due."
        )

    if lifestyle_compression:
        think_flags.append("lifestyle_compression")
        risks.append(
            "Your living expense assumption appears significantly lower than current spending — "
            "this plan may depend on unrealistic lifestyle cuts."
        )
        can_proceed_if.append(
            "Re-test with actual current living expenses to confirm affordability holds."
        )

    if abs_surplus < min_safe_surplus and not reconsider_flags:
        think_flags.append("low_abs_surplus")
        risks.append(
            f"Monthly surplus after all obligations is only ₹{abs_surplus:,.0f} — very thin cushion."
        )
        can_proceed_if.append(
            f"Ensure at least ₹{min_safe_surplus:,.0f}/month surplus in normal (non-spike) months."
        )

    # Double EMI burden: existing EMI still running at possession
    if total_existing_emi > 0 and "existing_emi_overload" not in reconsider_flags:
        existing_closure = (
            min(e.remaining_months for e in fc.existing_emi_list) if fc.existing_emi_list
            else fc.existing_emi_end_month
        )
        if existing_closure > possession_m:
            think_flags.append("existing_emi_at_possession")
            risks.append(
                "Your existing EMI is still running when full home loan EMI starts — double EMI burden."
            )
            can_proceed_if.append(
                "Close existing EMI before possession, or ensure surplus remains above minimum threshold."
            )

    # Life event risk
    life_risks = _life_event_risks(req, worst_month)
    if life_risks:
        think_flags.extend(["life_event_risk"] * len(life_risks))
        risks.extend(life_risks)
        for _ in life_risks:
            can_proceed_if.append(
                "Ensure planned major expense does not coincide with the peak stress phase."
            )

    # Construction-linked vs time-linked warning (item 25)
    time_linked_steps = [
        s for s in req.payment_journey.steps
        if s.schedule_type == "time_linked"
    ]
    if time_linked_steps and pd_det.property_type == "under_construction" and possession_m > 36:
        paid_early = sum(
            (s.mixed_self_amount + s.mixed_loan_amount) if s.funding_source == "Mixed"
            else (pd_det.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price" else (s.amount or 0))
            for s in time_linked_steps if s.timing_months <= 12
        )
        if paid_early > pd_det.base_price * 0.30:
            think_flags.append("early_corpus_drain")
            risks.append(
                f"Time-linked payments require >30% of property price in Year 1, "
                f"but possession is {possession_m} months away — cash leaves your corpus early."
            )
            can_proceed_if.append(
                "Check whether builder offers construction-linked payment option to reduce early corpus drain."
            )

    # Loan eligibility vs affordability note (item 9)
    emi_for_foir = (
        sum(loan_disb_val for loan_disb_val in [0])  # placeholder — FOIR computed in evaluator
    )

    # ── Positive reasoning ────────────────────────────────────────────────────
    if worst_stress < think_thresh:
        reasoning.append(
            f"Peak monthly commitment stays within {worst_stress:.0%} of income "
            f"— comfortable breathing room (threshold: {think_thresh:.0%})."
        )
    if min_buffer >= 6:
        reasoning.append(
            f"Emergency buffer remains above {min_buffer:.1f} months at all milestones — strong safety net."
        )
    if abs_surplus > min_safe_surplus:
        reasoning.append(
            f"Monthly surplus of ₹{abs_surplus:,.0f} provides adequate day-to-day flexibility."
        )
    if total_existing_emi > 0 and (
        min(e.remaining_months for e in fc.existing_emi_list) if fc.existing_emi_list
        else fc.existing_emi_end_month
    ) <= possession_m:
        reasoning.append(
            "Your existing EMI closes before possession — this significantly improves post-possession comfort."
        )
    if growth_band == "normal":
        reasoning.append("Conservative salary growth assumption makes this analysis more reliable.")

    # ── Final verdict & explanation ────────────────────────────────────────────
    if reconsider_flags:
        verdict = VerdictEnum.RECONSIDER
        main_issue = risks[0] if risks else "structural cash-flow risk"
        explanation = (
            f"Do not proceed in its current form — this home purchase creates financial stress "
            f"that is difficult to manage. The primary concern: {main_issue} "
            f"To make this viable, the changes listed below are required."
        )
    elif think_flags:
        verdict = VerdictEnum.THINK_CAREFULLY
        main_issue = risks[0] if risks else "cash-flow tightness in the worst phase"
        explanation = (
            f"This is not impossible, but the plan becomes fragile during the stress period. "
            f"The most critical condition: {main_issue} "
            f"Proceed only after confirming all the conditions listed below."
        )
    else:
        verdict = VerdictEnum.GOOD_TO_GO
        explanation = (
            "This home purchase appears manageable across the full timeline — including the worst phase, "
            "monthly surplus, and emergency buffer. Proceed, but protect the decision with the recommendations below."
        )

    return verdict, explanation, reasoning, risks, can_proceed_if, hard_gates


# ─────────────────────────────────────────────────────────────────────────────
# Confidence score (item 33)
# ─────────────────────────────────────────────────────────────────────────────

def confidence_score(
    req: EvaluationRequest,
    journey: List[Dict[str, Any]],
) -> Tuple[str, List[str]]:
    """
    Confidence depends on assumption quality, not just field completeness.

    High:   All key assumptions known and conservative.
    Medium: Some estimates or optimistic assumptions.
    Low:    Uncertain funding, high growth dependency, vague timing.
    """
    reasons: List[str] = []
    degraded = 0

    fc  = req.financial_context
    td  = req.timeline_details
    pd_ = req.property_details

    # Salary growth realism
    growth_band, _ = _salary_growth_band(fc.salary_growth_percent)
    if growth_band == "unrealistic":
        reasons.append(f"Salary growth of {fc.salary_growth_percent:.0f}%/year is unrealistic — results unreliable.")
        degraded += 3
    elif growth_band == "aggressive":
        reasons.append(f"Salary growth of {fc.salary_growth_percent:.0f}%/year is aggressive.")
        degraded += 2
    elif growth_band == "optimistic":
        reasons.append(f"Salary growth of {fc.salary_growth_percent:.0f}%/year is optimistic.")
        degraded += 1

    # Uncertain self-funding sources
    uncertain_steps = [
        s for s in req.payment_journey.steps
        if s.self_funding_source in ("future_savings", "uncertain")
    ]
    if uncertain_steps:
        reasons.append(f"{len(uncertain_steps)} payment tranche(s) rely on uncertain funding sources.")
        degraded += 2

    # Bonus as sole source for a tranche
    bonus_only_steps = [
        s for s in req.payment_journey.steps
        if s.self_funding_source == "bonus" and s.funding_source == "Self"
    ]
    if bonus_only_steps:
        uncertain_bonus = [
            e for e in fc.bonus_events
            if e.reliability == "uncertain"
        ]
        if uncertain_bonus:
            reasons.append("Uncertain bonus/ESOP is the sole source for a self-funded tranche.")
            degraded += 2

    # Possession delay not stress-tested for UC property
    if td.possession_delay_months == 0 and pd_.property_type == "under_construction":
        reasons.append("No possession delay tested — under-construction delays are common.")
        degraded += 1

    # Interiors excluded
    if pd_.interiors_mode == "none":
        reasons.append("Interiors/move-in cost excluded — actual possession-phase burden may be higher.")
        degraded += 1

    # Spouse income uncertain
    if fc.spouse_income > 0 and fc.spouse_income_stability == "uncertain":
        reasons.append("Spouse income is uncertain — plan depends on it partially.")
        degraded += 1

    # Rent overlap very short for UC property
    if fc.rent_overlap_months == 0 and pd_.property_type == "under_construction":
        reasons.append("Zero rent overlap assumed — unlikely for under-construction properties.")
        degraded += 1

    if degraded == 0:
        return "High", ["All key assumptions are known and conservative."]
    elif degraded <= 2:
        return "Medium", reasons
    else:
        return "Low", reasons


# ─────────────────────────────────────────────────────────────────────────────
# Self-funding gap checker
# ─────────────────────────────────────────────────────────────────────────────

def check_self_funding_gap(
    req: EvaluationRequest,
    journey: List[Dict[str, Any]],
) -> float:
    """
    Return total corpus shortfall across all self-funded tranche months.
    A negative corpus at a payment month signals a funding gap.
    """
    gap = 0.0
    for p in journey:
        if p["liquid_corpus_remaining"] <= 0 and p["one_time_payment"] > 0:
            gap += p["one_time_payment"]
    return gap


# ─────────────────────────────────────────────────────────────────────────────
# Lifestyle compression detector (item 30)
# ─────────────────────────────────────────────────────────────────────────────

def check_lifestyle_compression(req: EvaluationRequest) -> bool:
    """
    True if assumed living expenses are <70% of actual current spending.
    Signals that the plan relies on an unrealistic lifestyle cut.
    """
    fc = req.financial_context
    if fc.current_actual_monthly_expense <= 0:
        return False
    income = fc.monthly_salary + fc.other_monthly_income
    assumed = income * (fc.monthly_living_expenses_percent / 100)
    return assumed < 0.70 * fc.current_actual_monthly_expense
