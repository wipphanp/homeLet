"""
HomeTruth Decision OS — Main Evaluator Orchestrator (v2)

Orchestrates the full evaluation pipeline:
  1. Validate inputs (item 53)
  2. Compute true total cost (item 28 cost engine)
  3. Run month-by-month simulation (engine.py)
  4. Check corpus feasibility & self-funding gaps (item 4)
  5. Determine verdict with personalised thresholds (verdict.py)
  6. Build ranked recommendations (recommendations.py)
  7. Run stress scenarios (stress_scenarios.py)
  8. Compute confidence score & tax benefit
  9. Assemble 5-layer output (item 38)

Design principles:
  - Single responsibility: this module only orchestrates; computation lives in dedicated modules.
  - Stateless: no class-level state — safe for concurrent serverless execution.
  - Backwards compatible: legacy fields preserved alongside new 5-layer structure.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.models.schemas.evaluation import (
    EvaluationRequest,
    EvaluationResult,
    Layer1Verdict,
    Layer2PeakStress,
    Layer3Journey,
    Layer4WhyVerdict,
    Layer5WhatToDo,
    PropertyDetails,
    VerdictEnum,
)
from app.services.engine import (
    build_phase_journey,
    check_corpus_feasibility,
    _emi,
    _interiors_amount,
)
from app.services.verdict import (
    determine_verdict,
    confidence_score,
    check_self_funding_gap,
    check_lifestyle_compression,
    _salary_growth_band,
    detect_rent_overlap_danger,
    build_can_proceed_if_conditions,
    detect_buffer_erosion_warnings,
)
from app.services.recommendations import (
    build_recommendations,
    tax_note,
    opportunity_cost_note,
)
from app.services.stress_scenarios import run_all_scenarios


# ─────────────────────────────────────────────────────────────────────────────
# Cost engine
# ─────────────────────────────────────────────────────────────────────────────

def calculate_total_cost(pd: PropertyDetails) -> Dict[str, float]:
    """
    Compute true total cash commitment (item 28a — Cost Engine).

    GST applies only to under_construction properties.
    Interiors are included if configured — otherwise flagged as excluded.
    TDS under Section 194-IA (1% on properties > ₹50L) is included by default.
    """
    gst_p = pd.base_price * (pd.gst_property_rate / 100) if pd.property_type == "under_construction" else 0.0
    gst_o = pd.other_charges * (pd.gst_other_charges_rate / 100) if pd.property_type == "under_construction" else 0.0
    stamp  = pd.base_price * (pd.stamp_duty_rate / 100)
    interiors = _interiors_amount(pd.base_price, pd.interiors_mode, pd.interiors_custom_amount)

    # TDS under Section 194-IA: mandatory for properties > ₹50L
    # Buyer deducts 1% from payment to seller and deposits with govt
    # This is a cash outflow for the buyer (recovered via seller's tax credit, not buyer's)
    tds = 0.0
    if pd.include_tds and pd.base_price > 5_000_000:
        tds = pd.base_price * (pd.tds_rate_percent / 100)

    total = pd.base_price + gst_p + pd.other_charges + gst_o + stamp + pd.registration_fee + interiors + tds
    return {
        "property_price":          pd.base_price,
        "gst_on_property":         gst_p,
        "other_charges":           pd.other_charges,
        "gst_on_other_charges":    gst_o,
        "stamp_duty":              stamp,
        "registration":            pd.registration_fee,
        "tds_section_194ia":       tds,
        "interiors_estimate":      interiors,
        "total_cash_you_will_pay": total,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Input validation (item 53)
# ─────────────────────────────────────────────────────────────────────────────

def validate_request(req: EvaluationRequest) -> None:
    """
    Hard validations raise ValueError (→ HTTP 422).
    Soft warnings are collected by _input_quality_warnings() below.
    """
    pd_  = req.property_details
    fc   = req.financial_context
    ld   = req.loan_details
    pj   = req.payment_journey

    total_income = fc.monthly_salary + fc.other_monthly_income
    if total_income <= 0:
        raise ValueError("Total monthly income must be greater than zero.")
    if pd_.base_price <= 0:
        raise ValueError("Base property price must be greater than zero.")
    if fc.liquid_savings < 0:
        raise ValueError("Liquid savings cannot be negative.")
    if not pj.steps:
        raise ValueError("Payment journey must have at least one step.")
    if not ld.take_loan and any(s.funding_source == "Loan" for s in pj.steps):
        raise ValueError("Loan set to No, but payment steps include Loan-funded entries.")
    if ld.take_loan:
        has_loan_steps = any(s.funding_source in ("Loan", "Mixed") for s in pj.steps)
        if pd_.property_type == "ready_to_move":
            if not has_loan_steps and (not ld.loan_amount or ld.loan_amount <= 0):
                raise ValueError("Loan amount is required when taking a loan for a ready-to-move property (or mark some steps as Loan-funded).")
        if pd_.property_type == "under_construction":
            if req.timeline_details.possession_in_months <= 0:
                raise ValueError("Target completion (months) must be greater than 0 for under-construction properties.")
            if has_loan_steps:
                for s in pj.steps:
                    if s.funding_source in ("Loan", "Mixed") and s.timing_months > req.timeline_details.possession_in_months:
                        raise ValueError("Loan tranche timing cannot exceed target completion month for under-construction properties.")
            if ld.tranche_mode == "milestone" and not has_loan_steps:
                if not ld.loan_amount or ld.loan_amount <= 0:
                    raise ValueError("Loan amount is required for milestone-based tranche calculation.")
    if ld.interest_rate < 4 or ld.interest_rate > 18:
        raise ValueError(f"Interest rate {ld.interest_rate}% is outside the valid range (4–18%).")
    if ld.tenure_years < 1 or ld.tenure_years > 30:
        raise ValueError(f"Loan tenure {ld.tenure_years} years is outside the valid range (1–30).")

    loan_from_steps = sum(
        s.mixed_loan_amount if s.funding_source == "Mixed"
        else (pd_.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price" else (s.amount or 0))
        for s in pj.steps if s.funding_source in ("Loan", "Mixed")
    )
    if ld.take_loan and loan_from_steps > 0:
        total_loan = loan_from_steps
    elif ld.take_loan and ld.loan_amount and ld.loan_amount > 0:
        total_loan = ld.loan_amount
    else:
        total_loan = 0.0
    cost = calculate_total_cost(pd_)["total_cash_you_will_pay"]
    if total_loan > cost * 1.05:
        raise ValueError("Loan-funded amount exceeds total property cost — please verify payment entries.")

    total_existing = (
        sum(e.emi_amount for e in fc.existing_emi_list)
        if fc.existing_emi_list else fc.existing_emis
    )
    if total_existing >= total_income:
        raise ValueError("Existing EMIs already exceed total monthly income — home purchase not viable.")

    if fc.rent_after_possession == "reduces":
        if not fc.rent_reduces_to or fc.rent_reduces_to <= 0:
            raise ValueError("Rent 'reduces' mode requires a reduced rent amount.")
        if fc.rent_reduces_to > fc.current_monthly_rent:
            raise ValueError("Reduced rent cannot exceed current rent.")


# ─────────────────────────────────────────────────────────────────────────────
# Input quality warnings (soft checks, item 53 + item 37)
# ─────────────────────────────────────────────────────────────────────────────

def _input_quality_warnings(req: EvaluationRequest) -> List[str]:
    """
    Soft warnings for unusual but not invalid inputs.
    Displayed to the user; do not block evaluation.
    Tone: respectful — "Please review" not blame.
    """
    warns: List[str] = []
    fc   = req.financial_context
    pd_  = req.property_details
    ld   = req.loan_details

    income = fc.monthly_salary + fc.other_monthly_income
    living_assumed = income * (fc.monthly_living_expenses_percent / 100)

    if living_assumed < 0.25 * income:
        warns.append("Living expenses below 25% of income may be unrealistic for most households.")
    if living_assumed > 0.80 * income:
        warns.append("Living expenses above 80% of income leave very little capacity for EMI and savings.")

    _, growth_msg = _salary_growth_band(fc.salary_growth_percent)
    if growth_msg:
        warns.append(growth_msg)

    if fc.rent_after_possession == "stops" and fc.rent_overlap_months == 0:
        warns.append(
            "Rent stopping exactly at possession is optimistic — "
            "most families need 1–3 months for interiors and shifting."
        )

    # GAP 9: Proactively warn for stamp duty/GST/registration marked as loan-funded
    atypical_loan_funded = [
        s for s in req.payment_journey.steps
        if s.funding_source in ("Loan", "Mixed")
        and s.step_type in ("Stamp Duty + Registration", "Other Charges", "GST")
    ]
    if atypical_loan_funded:
        atypical_names = ', '.join(s.step_type for s in atypical_loan_funded)
        total_atypical = sum(
            s.mixed_loan_amount if s.funding_source == "Mixed"
            else (pd_.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price" else float(s.amount or 0))
            for s in atypical_loan_funded
        )
        warns.append(
            f"Stamp duty, registration, and GST (₹{total_atypical:,.0f}) are marked as loan-funded. "
            f"Banks typically do NOT fund {atypical_names}. "
            "Please confirm with your lender — you may need to arrange this amount separately."
        )

    if fc.liquid_savings < income * 3:
        warns.append("Current liquid savings are below 3 months of income — low starting buffer.")

    if ld.take_loan and ld.loan_amount and ld.loan_amount > 0:
        loan_from_steps = sum(
            s.mixed_loan_amount if s.funding_source == "Mixed"
            else (pd_.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price" else (s.amount or 0))
            for s in req.payment_journey.steps if s.funding_source in ("Loan", "Mixed")
        )
        if loan_from_steps > 0:
            diff_pct = abs(loan_from_steps - ld.loan_amount) / max(1.0, float(ld.loan_amount)) * 100
            if diff_pct > 10:
                warns.append(
                    f"Loan amount (₹{ld.loan_amount:,.0f}) differs from loan tranches in payment journey (₹{loan_from_steps:,.0f})."
                )

    if pd_.property_type == "under_construction" and req.timeline_details.possession_delay_months == 0:
        warns.append(
            "No possession delay assumed. Under-construction properties commonly face 6–12 month delays. "
            "Consider running the delay stress scenario."
        )

    if fc.rental_income_expected > 0 and pd_.purpose == "self_use":
        warns.append(
            "Rental income is set but property purpose is self-use — please verify this is intentional."
        )

    # Subvention scheme detection heuristic: all loan-funded + zero pre-EMI
    if ld.pre_emi_mode is False and pd_.property_type == "under_construction":
        warns.append(
            "Full EMI from first disbursement for under-construction property suggests a subvention scheme. "
            "Verify who pays interest during construction — subvention schemes can hide risk."
        )

    # Loan valuation gap warning — banks often value 10-20% below agreement value
    if ld.take_loan and ld.loan_amount and ld.loan_amount > 0:
        ltv_ratio = ld.loan_amount / pd_.base_price if pd_.base_price > 0 else 0
        if ltv_ratio > 0.75:
            valuation_gap_10pct = pd_.base_price * 0.10
            shortfall = ld.loan_amount - (pd_.base_price * 0.90)  # if bank values at 90%
            if shortfall > 0:
                warns.append(
                    f"Loan-to-value ratio is {ltv_ratio:.0%}. Banks often value properties 10–20% below "
                    f"agreement value. If bank values this at 90% (₹{pd_.base_price * 0.90:,.0f}), "
                    f"your approved loan may be ₹{shortfall:,.0f} less than planned — "
                    f"requiring additional self-funding. Confirm property valuation with your lender before booking."
                )

    # TDS reminder for properties > ₹50L
    if pd_.base_price > 5_000_000 and pd_.include_tds:
        tds_amount = pd_.base_price * (pd_.tds_rate_percent / 100)
        warns.append(
            f"TDS of ₹{tds_amount:,.0f} (Section 194-IA, {pd_.tds_rate_percent:.0f}% of ₹{pd_.base_price:,.0f}) "
            f"must be deducted and deposited with the government at each payment to the seller. "
            f"This is a legal obligation — ensure you have Form 26QB filed for each instalment."
        )

    # Living expense inflation note
    if fc.living_expense_inflation_percent > 0:
        base_living = (fc.monthly_salary + fc.other_monthly_income) * (fc.monthly_living_expenses_percent / 100)
        living_at_5yr = base_living * (1 + fc.living_expense_inflation_percent / 100) ** 5
        warns.append(
            f"Living expenses are projected to grow at {fc.living_expense_inflation_percent:.0f}%/year "
            f"(₹{base_living:,.0f}/month today → ₹{living_at_5yr:,.0f}/month in 5 years). "
            f"This is factored into the simulation."
        )

    return warns


# ─────────────────────────────────────────────────────────────────────────────
# Tax benefit engine (item 46)
# ─────────────────────────────────────────────────────────────────────────────

def _tax_benefit(req: EvaluationRequest, total_loan: float, emi: float) -> Dict[str, float]:
    """
    Secondary to cash flow — shown as effective-cost insight, not a verdict input.
    Tax relief cannot convert a structurally unsafe case into Good to Go.
    """
    fc = req.financial_context
    ld = req.loan_details

    if not ld.take_loan or total_loan <= 0 or fc.tax_regime == "new":
        return {"section_24b": 0.0, "section_80c": 0.0, "monthly_benefit": 0.0}

    annual_interest   = total_loan * (ld.interest_rate / 100)
    annual_principal  = max(0.0, emi * 12 - annual_interest)

    # Section 24(b): UC pre-EMI interest deductible only after possession
    if req.property_details.property_type == "under_construction":
        interest_ded = 0.0
    else:
        cap = 200_000 if req.property_details.purpose in ("self_use", "family", "emotional") else annual_interest
        interest_ded = min(cap, annual_interest)

    # Section 80C principal (up to ₹1.5L; skip if 80C already exhausted)
    principal_ded = 0.0 if fc.section_80c_already_exhausted else min(150_000, annual_principal)

    saving = (interest_ded + principal_ded) * (fc.tax_slab_percent / 100)
    return {
        "section_24b":     interest_ded,
        "section_80c":     principal_ded,
        "monthly_benefit": saving / 12,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 5-Layer output builder (item 38)
# ─────────────────────────────────────────────────────────────────────────────

def _build_five_layers(
    verdict: VerdictEnum,
    explanation: str,
    journey: List[Dict[str, Any]],
    worst: Dict[str, Any],
    reasoning: List[str],
    risks: List[str],
    recommendations: List[Dict[str, Any]],
    can_proceed_if: List[str],
    hard_gates: List[str],
    possession_m: int,
    rent_overlap_months: int,
) -> Tuple[Layer1Verdict, Layer2PeakStress, Layer3Journey, Layer4WhyVerdict, Layer5WhatToDo]:
    """
    Build the structured 5-layer output for UI rendering.

    Layer 3 identifies narrative phases:
      Early   → months 0 to 1/3 of possession
      Mid     → 1/3 to 2/3 of possession
      Peak    → worst month ± 3
      Stable  → post rent-overlap
    """
    # Layer 1
    l1 = Layer1Verdict(verdict=verdict, one_line_reason=explanation[:200])

    # Layer 2
    l2 = Layer2PeakStress(
        worst_phase_label=worst.get("phase_label", "Unknown"),
        worst_month=worst.get("month", 0),
        income_at_worst=worst.get("income", 0),
        outflow_at_worst=worst.get("total_outflow", 0),
        surplus_at_worst=worst.get("surplus", 0),
        stress_ratio=worst.get("stress_ratio", 0),
    )

    # Layer 3 — journey narrative
    def _avg_surplus(months_range):
        ph = [p for p in journey if p["month"] in months_range]
        return sum(p["surplus"] for p in ph) / max(1, len(ph))

    early_end = max(1, possession_m // 3)
    mid_end   = max(early_end + 1, 2 * possession_m // 3)
    stable_start = possession_m + rent_overlap_months

    phase_labels = ["Early Phase", "Mid Phase", "Peak Stress", "Stabilisation"]
    phase_summaries = [
        f"Months 0–{early_end}: Booking, stamp duty, first tranches. "
        f"Avg surplus ≈₹{_avg_surplus(range(0, early_end)):,.0f}/month.",
        f"Months {early_end}–{mid_end}: Construction tranches, pre-EMI builds. "
        f"Avg surplus ≈₹{_avg_surplus(range(early_end, mid_end)):,.0f}/month.",
        f"Around month {worst.get('month', possession_m)}: "
        f"Worst outflow ₹{worst.get('total_outflow', 0):,.0f} vs income ₹{worst.get('income', 0):,.0f}, "
        f"leaving ₹{worst.get('surplus', 0):,.0f} surplus.",
        f"Month {stable_start}+: Rent stops, full EMI continues. "
        f"Avg surplus ≈₹{_avg_surplus(range(stable_start, stable_start + 12)):,.0f}/month.",
    ]
    l3 = Layer3Journey(phase_labels=phase_labels, phase_summaries=phase_summaries)

    # Layer 4 — GAP 8: structured worst-month breakdown
    _w = worst
    worst_components = {k: v for k, v in {
        'Pre-EMI': _w.get('pre_emi', 0),
        'Home loan EMI': _w.get('full_emi', 0),
        'Rent': _w.get('rent', 0),
        'Existing EMI': _w.get('existing_emi', 0),
        'Maintenance': _w.get('maintenance', 0),
        'Living expenses': _w.get('living_expenses', 0),
        'One-time payment': _w.get('one_time_payment', 0),
    }.items() if v > 0}
    components_str = ', '.join(f'₹{v:,.0f} ({k})' for k, v in sorted(worst_components.items(), key=lambda x: -x[1]))
    worst_month_breakdown = (
        f"At month {_w.get('month', 0)} ({_w.get('phase_label', 'Peak')}): "
        f"total outflow ₹{_w.get('total_outflow', 0):,.0f} = {components_str}. "
        f"Against income of ₹{_w.get('income', 0):,.0f}, this leaves ₹{_w.get('surplus', 0):,.0f} surplus."
    )
    top_reasons = (reasoning + risks)[:2] + [worst_month_breakdown]
    l4 = Layer4WhyVerdict(top_reasons=top_reasons[:3])

    # Layer 5 — what to do
    l5 = Layer5WhatToDo(
        recommendations=recommendations,
        can_proceed_if=can_proceed_if,
        hard_gates=hard_gates,
    )

    return l1, l2, l3, l4, l5


# ─────────────────────────────────────────────────────────────────────────────
# EMI end-month legacy helper
# ─────────────────────────────────────────────────────────────────────────────

def _buffer_months_int(selection: str) -> int:
    return {"Less than 3 months": 2, "3-6 months": 4, "6-12 months": 6, "More than 12 months": 12}.get(selection, 4)


# ─────────────────────────────────────────────────────────────────────────────
# Main evaluate()
# ─────────────────────────────────────────────────────────────────────────────

def evaluate(req: EvaluationRequest) -> EvaluationResult:
    """
    Full evaluation pipeline entry point.

    Steps:
      validate → cost → simulate → gaps → verdict → recs → scenarios → tax → output
    """
    # ── 1. Validate ────────────────────────────────────────────────────────────
    validate_request(req)

    pd_  = req.property_details
    fc   = req.financial_context
    ld   = req.loan_details

    # ── 2. Cost breakdown ──────────────────────────────────────────────────────
    cost_breakdown = calculate_total_cost(pd_)
    total_cost     = cost_breakdown["total_cash_you_will_pay"]

    # ── 3. Simulate journey ────────────────────────────────────────────────────
    journey, final_corpus, loan_disb = build_phase_journey(req)

    # ── 4. Derived financials ──────────────────────────────────────────────────
    total_loan     = sum(loan_disb.values())
    emi            = _emi(total_loan, ld.interest_rate, ld.tenure_years) if ld.take_loan else 0.0
    stress_emi_2pct = _emi(total_loan, ld.interest_rate + 2, ld.tenure_years) if ld.take_loan else 0.0
    total_interest = max(0.0, emi * ld.tenure_years * 12 - total_loan)

    income = fc.monthly_salary + fc.other_monthly_income
    foir        = (emi + (sum(e.emi_amount for e in fc.existing_emi_list) if fc.existing_emi_list else fc.existing_emis)) / income if income > 0 else 0.0
    stress_foir = (stress_emi_2pct + (sum(e.emi_amount for e in fc.existing_emi_list) if fc.existing_emi_list else fc.existing_emis)) / income if income > 0 else 0.0

    td = req.timeline_details
    if pd_.property_type == "ready_to_move":
        possession_m = 0
    elif td.possession_in_months and td.possession_in_months > 0:
        possession_m = int(td.possession_in_months)
    else:
        possession_m = max((s.timing_months for s in req.payment_journey.steps), default=24)
    possession_m += td.possession_delay_months

    # ── 5. Checks ─────────────────────────────────────────────────────────────
    gap             = check_self_funding_gap(req, journey)
    feasibility_gaps = check_corpus_feasibility(journey, req)
    lifestyle_warn  = check_lifestyle_compression(req)
    input_warns     = _input_quality_warnings(req)

    # GAP 7: Payment coverage calculation
    total_planned_payments = sum(
        (s.mixed_self_amount + s.mixed_loan_amount) if s.funding_source == "Mixed"
        else (pd_.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price" else float(s.amount or 0))
        for s in req.payment_journey.steps
    )
    payment_coverage_pct = (total_planned_payments / total_cost * 100) if total_cost > 0 else 0.0
    if payment_coverage_pct < 99:
        payment_coverage_status = "below_99"
    elif payment_coverage_pct < 100:
        payment_coverage_status = "small_gap"
    elif payment_coverage_pct <= 101:
        payment_coverage_status = "good"
    else:
        payment_coverage_status = "extra_buffer"

    # GAP 3: Bank eligibility vs HomeTruth affordability note
    bank_eligible_foir = ((emi + (sum(e.emi_amount for e in fc.existing_emi_list) if fc.existing_emi_list else fc.existing_emis)) / income) if income > 0 else 0.0
    bank_foir_limit = 0.55
    bank_eligible = bank_eligible_foir <= bank_foir_limit
    if bank_eligible:
        bank_eligibility_note = (
            f"Bank FOIR eligibility: {bank_eligible_foir:.0%} ≤ {bank_foir_limit:.0%} limit — your loan likely qualifies. "
            "However, bank eligibility ≠ affordability. HomeTruth evaluates month-by-month cash flow safety, "
            "not just the FOIR ratio. A bank-eligible loan can still strain your lifestyle."
        )
    else:
        bank_eligibility_note = (
            f"Bank FOIR: {bank_eligible_foir:.0%} exceeds typical bank limit of {bank_foir_limit:.0%}. "
            "Your loan application may face scrutiny — consider reducing loan amount or closing existing EMI first."
        )

    # GAP 4: Rent+EMI overlap danger analysis
    think_thresh = 0.90  # default; personalised below if needed
    rent_overlap_danger_result = detect_rent_overlap_danger(journey, req, possession_m, think_thresh)

    # GAP 2: Buffer erosion warnings
    buffer_erosion_warns = detect_buffer_erosion_warnings(journey)
    if buffer_erosion_warns:
        input_warns.extend(buffer_erosion_warns)

    if lifestyle_warn and not any("living expense" in w.lower() for w in input_warns):
        input_warns.append(
            "Your assumed living expenses are significantly lower than current actual spending — "
            "the plan may rely on unrealistic lifestyle cuts."
        )

    # ── 6. Verdict ────────────────────────────────────────────────────────────
    verdict, explanation, reasoning, risks, can_proceed_if_base, hard_gates = determine_verdict(
        journey, req, gap, lifestyle_warn
    )

    # GAP 5: Enrich can_proceed_if with quantified ₹ conditions
    can_proceed_if_enriched = build_can_proceed_if_conditions(
        journey=journey,
        req=req,
        verdict_str=verdict.value if hasattr(verdict, 'value') else str(verdict),
        possession_m=possession_m,
        total_loan=total_loan,
        full_emi=emi,
        income=income,
        min_safe_surplus=income * 0.05,
    )
    # Merge: enriched conditions first, then any base conditions not duplicated
    can_proceed_if = can_proceed_if_enriched + [c for c in can_proceed_if_base if c not in can_proceed_if_enriched]

    # ── 7. Recommendations ────────────────────────────────────────────────────
    recs_structured = build_recommendations(req, journey, verdict, risks, gap)
    recs_plain      = [f"{r['action']} — {r['why']}" for r in recs_structured]

    # ── 8. Confidence ─────────────────────────────────────────────────────────
    conf_level, conf_reasons = confidence_score(req, journey)

    # ── 9. Tax ────────────────────────────────────────────────────────────────
    tax   = _tax_benefit(req, total_loan, emi)
    t_note = tax_note(req, tax["monthly_benefit"])

    # ── 10. Opportunity cost ──────────────────────────────────────────────────
    peak_outflow = max((p["total_outflow"] for p in journey), default=0.0)
    opp_note = opportunity_cost_note(req, verdict, peak_outflow)

    # ── 11. Stress scenarios ──────────────────────────────────────────────────
    stress_scenarios = run_all_scenarios(req, verdict)

    # ── 12. Key journey stats ─────────────────────────────────────────────────
    worst = max(journey, key=lambda p: p["stress_ratio"]) if journey else {}

    stress_months  = [p for p in journey if p["stress_ratio"] > 0.90]
    sustained      = len(stress_months) > 3

    # Remaining buffer post-simulation
    rent_after = (
        0.0 if fc.rent_after_possession == "stops"
        else (fc.rent_reduces_to if fc.rent_after_possession == "reduces" else fc.current_monthly_rent)
    )
    existing_emi_post = sum(
        e.emi_amount for e in fc.existing_emi_list
        if e.remaining_months > possession_m
    ) if fc.existing_emi_list else (fc.existing_emis if fc.existing_emi_end_month > possession_m else 0.0)

    burn_post       = income * (fc.monthly_living_expenses_percent / 100) + existing_emi_post + rent_after + emi
    buffer_remaining = (final_corpus / burn_post) if burn_post > 0 else 999.0

    # Buffer journey at key milestones
    key_months  = sorted(set([0] + [s.timing_months for s in req.payment_journey.steps] + [possession_m]))
    buffer_journey = []
    for km in key_months:
        match = next((p for p in journey if p["month"] == km), None)
        if match:
            bm = match["buffer_months"]
            buffer_journey.append({
                "month":         km,
                "label":         match["phase_label"],
                "buffer_months": bm,
                "corpus":        match["liquid_corpus_remaining"],
                "status": (
                    "Strong"      if bm >= 12 else
                    "Comfortable" if bm >= 6  else
                    "Acceptable"  if bm >= 3  else
                    "Weak"        if bm >= 1  else
                    "Dangerous"
                ),
            })

    # Payment timeline preview
    timeline_preview = [
        {
            "label":  f"{s.step_type} (+{0 if pd_.property_type == 'ready_to_move' else s.timing_months}m)",
            "amount": f"₹{(pd_.base_price * (s.percent or 0) / 100 if s.value_type == '% of Property Price' else (s.amount or 0)):,.0f}",
            "source": s.funding_source,
        }
        for s in sorted(req.payment_journey.steps, key=lambda x: x.timing_months)
    ]

    # ── 13. 5-Layer output ────────────────────────────────────────────────────
    l1, l2, l3, l4, l5 = _build_five_layers(
        verdict, explanation, journey, worst,
        reasoning, risks, recs_structured, can_proceed_if, hard_gates,
        possession_m, fc.rent_overlap_months,
    )

    # ── 14. Legacy fields ─────────────────────────────────────────────────────
    # Score: 0–100 based on actual metrics, not just verdict bucket
    # Components:
    #   - Stress ratio (40 pts): lower is better, 0.6→40, 1.0→0
    #   - Surplus adequacy (25 pts): surplus vs min_safe_surplus
    #   - Buffer health (20 pts): buffer months vs target
    #   - Confidence (15 pts): High=15, Medium=10, Low=5
    _worst_stress = max((p["stress_ratio"] for p in journey), default=1.0)
    _min_surplus  = min((p["surplus"] for p in journey), default=0.0)
    _min_buffer   = min((p["buffer_months"] for p in journey), default=0.0)

    # Stress component: 40 pts. ratio 0.5→40, 0.7→30, 0.9→15, 1.0→5, >1.1→0
    stress_score = max(0, min(40, 40 * (1.1 - _worst_stress) / 0.6))

    # Surplus component: 25 pts. Based on surplus vs income*0.10
    income_ref = fc.monthly_salary + fc.other_monthly_income
    surplus_target = max(income_ref * 0.10, 15000)
    if _min_surplus >= surplus_target:
        surplus_score = 25.0
    elif _min_surplus >= 0:
        surplus_score = 25.0 * (_min_surplus / surplus_target)
    else:
        surplus_score = max(0, 10.0 * (1 + _min_surplus / surplus_target))

    # Buffer component: 20 pts. 6+ months→20, 3→12, 1→5, <1→0
    buffer_score = max(0, min(20, 20 * min(_min_buffer, 6) / 6))

    # Confidence component: 15 pts
    conf_score_pts = {"High": 15, "Medium": 10, "Low": 5}.get(conf_level, 10)

    calculated_score = round(stress_score + surplus_score + buffer_score + conf_score_pts, 0)
    calculated_score = max(5, min(98, calculated_score))  # clamp to 5–98

    cash_flow_series = [
        {"month": p["month"], "savings": p["liquid_corpus_remaining"], "outflow": p["one_time_payment"]}
        for p in journey
    ]

    # ── 15. Assemble result ───────────────────────────────────────────────────
    return EvaluationResult(
        # 5-layer
        layer1=l1, layer2=l2, layer3=l3, layer4=l4, layer5=l5,
        # Core
        total_cost=total_cost,
        cost_breakdown=cost_breakdown,
        verdict=verdict,
        verdict_explanation=explanation,
        # Stress summary
        worst_phase=worst,
        worst_stress_ratio=round(max((p["stress_ratio"] for p in journey), default=0.0), 4),
        worst_surplus=round(min((p["surplus"] for p in journey), default=0.0), 0),
        stress_duration_months=len(stress_months),
        is_sustained_stress=sustained,
        # Journey
        phase_journey=journey,
        emergency_buffer_journey=buffer_journey,
        # Corpus
        savings_after_purchase=max(0.0, final_corpus),
        self_funding_gap=gap,
        corpus_feasibility_gaps=feasibility_gaps,
        # Warnings
        lifestyle_compression_warning=lifestyle_warn,
        salary_growth_realistic=fc.salary_growth_percent <= 12,
        input_quality_warnings=input_warns,
        # Why
        reasoning=reasoning,
        risks=risks,
        recommendations_ranked=[dict(r) for r in recs_structured],
        can_proceed_if=can_proceed_if,
        hard_gates=hard_gates,
        # Confidence
        confidence_level=conf_level,
        confidence_reasons=conf_reasons,
        # Loan
        loan_summary={
            "principal":                          total_loan,
            "emi":                                emi,
            "total_interest":                     total_interest,
            "foir":                               foir * 100,
            "stress_foir_2pct":                   stress_foir * 100,
            "tax_savings_monthly":                tax["monthly_benefit"],
            "pre_emi_peak":                       max((p["pre_emi"] for p in journey), default=0.0),
            "monthly_surplus_pre_possession":     min((p["surplus"] for p in journey if p["month"] < possession_m), default=0.0),
            "monthly_surplus_post_possession":    min((p["surplus"] for p in journey if p["month"] >= possession_m + fc.rent_overlap_months), default=0.0),
            "rent_before_possession":             fc.current_monthly_rent,
            "rent_after_possession":              rent_after,
            "emergency_buffer_required_months":   float(_buffer_months_int(fc.emergency_buffer_months)),
            "emergency_buffer_remaining_months":  min(buffer_remaining, 999.0),
            "construction_months":                float(possession_m),
        },
        # Stress tests
        stress_test={
            "stress_emi_2pct":   stress_emi_2pct,
            "emi_increase_2pct": stress_emi_2pct - emi,
            "stress_foir_2pct":  stress_foir * 100,
        },
        stress_scenarios=stress_scenarios,
        # Tax
        tax_benefits=tax,
        tax_note=t_note,
        # Opportunity
        opportunity_cost_note=opp_note,
        # Timeline
        timeline_preview=timeline_preview,
        # GAP 3: Bank eligibility note
        bank_eligibility_note=bank_eligibility_note,
        # GAP 4: Rent+EMI overlap danger
        rent_overlap_danger=rent_overlap_danger_result,
        # GAP 7: Payment coverage
        payment_coverage_percent=round(payment_coverage_pct, 2),
        payment_coverage_status=payment_coverage_status,
        # Save/resume
        analysis_id=req.analysis_id,
        recalculated_from_saved=req.analysis_id is not None,
        # Legacy
        cash_flow_series=cash_flow_series,
        score=float(calculated_score),
        monthly_outflow_peak=peak_outflow,
        recommendations=recs_plain,
    )
