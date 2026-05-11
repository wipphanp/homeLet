"""
HomeTruth Decision OS — Ranked Recommendation Engine (v2)

Design principles:
  - Recommendations are root-cause driven: ranked by which stress driver they fix first.
  - Every recommendation is quantified with ₹ impact — no vague advice.
  - Three verdict tiers drive different recommendation styles:
      Good to Go   → protect & optimise
      Think Carefully → conditional "proceed only if"
      Reconsider   → corrective "do not proceed unless"
  - Price-vs-delay trade-off is calculated, not assumed.
  - Stateless, cloud-safe.
"""

from __future__ import annotations

from typing import List, Dict, Any

from app.models.schemas.evaluation import VerdictEnum, EvaluationRequest
from app.services.engine import _emi


# ─────────────────────────────────────────────────────────────────────────────
# Recommendation factory
# ─────────────────────────────────────────────────────────────────────────────

def _rec(
    action: str,
    why: str,
    rupee_impact: str,
    difficulty: str,
    priority: str,
    risk_solved: str,
    impact_score: int = 5,      # 1–10: used for sorting; higher = more impactful
) -> Dict[str, Any]:
    return {
        "action":       action,
        "why":          why,
        "rupee_impact": rupee_impact,
        "difficulty":   difficulty,          # easy | medium | hard
        "priority":     priority,            # Must Do | Strongly Recommended | Optional
        "risk_solved":  risk_solved,         # maps to stress driver
        "impact_score": impact_score,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Root-cause stress driver identification (items 35, 57)
# ─────────────────────────────────────────────────────────────────────────────

def _identify_stress_drivers(worst_phase: Dict[str, Any]) -> List[str]:
    """
    Rank outflow components in the worst phase from highest to lowest.
    Returns ordered list of driver names so recommendations can target the top drivers first.
    """
    components = [
        ("pre_emi",         worst_phase.get("pre_emi", 0)),
        ("full_emi",        worst_phase.get("full_emi", 0)),
        ("rent",            worst_phase.get("rent", 0)),
        ("existing_emi",    worst_phase.get("existing_emi", 0)),
        ("one_time",        worst_phase.get("one_time_payment", 0)),
        ("living",          worst_phase.get("living_expenses", 0)),
        ("maintenance",     worst_phase.get("maintenance", 0)),
    ]
    ranked = sorted(components, key=lambda x: x[1], reverse=True)
    # Return driver names that are material (>0)
    return [name for name, val in ranked if val > 0]


# ─────────────────────────────────────────────────────────────────────────────
# Down payment optimisation calculator (item 23)
# ─────────────────────────────────────────────────────────────────────────────

def _down_payment_rec(
    total_loan: float,
    interest_rate: float,
    tenure_years: int,
    current_emi: float,
    current_surplus: float,
) -> Dict[str, Any]:
    """
    Find the loan reduction amount that lifts surplus above the safe threshold.
    Tries ₹5L, ₹10L, ₹15L, ₹20L and picks the minimum effective amount.
    """
    for reduction in [500_000, 1_000_000, 1_500_000, 2_000_000, 3_000_000]:
        new_loan = max(0, total_loan - reduction)
        if new_loan <= 0:
            break
        new_emi = _emi(new_loan, interest_rate, tenure_years)
        emi_saving = current_emi - new_emi
        new_surplus = current_surplus + emi_saving
        if new_surplus >= 15_000:       # ₹15K minimum surplus threshold
            return _rec(
                action=f"Reduce loan by ₹{reduction:,.0f} by increasing down payment",
                why=(
                    f"Current surplus is tight at ₹{current_surplus:,.0f}/month. "
                    f"Reducing loan by ₹{reduction:,.0f} brings EMI down and lifts monthly surplus."
                ),
                rupee_impact=(
                    f"EMI reduces by ₹{emi_saving:,.0f}/month; "
                    f"monthly surplus improves from ₹{current_surplus:,.0f} to ₹{new_surplus:,.0f}"
                ),
                difficulty="hard",
                priority="Must Do",
                risk_solved="low_surplus",
                impact_score=9,
            )
    # If none of the above works, recommend the largest bracket
    reduction = 2_000_000
    new_emi = _emi(max(0, total_loan - reduction), interest_rate, tenure_years)
    emi_saving = current_emi - new_emi
    return _rec(
        action=f"Reduce loan by at least ₹{reduction:,.0f}",
        why="Monthly surplus requires significant EMI reduction.",
        rupee_impact=f"EMI reduces by approx ₹{emi_saving:,.0f}/month",
        difficulty="hard",
        priority="Must Do",
        risk_solved="low_surplus",
        impact_score=9,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Payment timing optimisation (item 24)
# ─────────────────────────────────────────────────────────────────────────────

def _detect_bunched_payments(req: EvaluationRequest) -> List[Dict[str, Any]]:
    """
    Detect self-funded tranches that are bunched ≤3 months apart and both large
    (>₹5L). Suggests shifting one by 6 months to smooth corpus drain.
    """
    recs = []
    steps = sorted(
        [s for s in req.payment_journey.steps if s.funding_source in ("Self", "Mixed")],
        key=lambda s: s.timing_months,
    )
    pd_ = req.property_details

    for i in range(len(steps) - 1):
        s1, s2 = steps[i], steps[i + 1]
        gap = s2.timing_months - s1.timing_months

        # Compute amounts
        def _amt(s):
            if s.funding_source == "Mixed":
                return s.mixed_self_amount
            return (
                pd_.base_price * (s.percent or 0) / 100
                if s.value_type == "% of Property Price"
                else (s.amount or 0)
            )

        a1, a2 = _amt(s1), _amt(s2)
        if gap <= 3 and a1 > 500_000 and a2 > 500_000:
            recs.append(_rec(
                action=(
                    f"Shift '{s2.step_type}' payment (₹{a2:,.0f}) by 6 months "
                    f"(from month {s2.timing_months} to month {s2.timing_months + 6})"
                ),
                why=(
                    f"Two large self-funded payments (₹{a1:,.0f} + ₹{a2:,.0f}) "
                    f"are only {gap} months apart — this drains corpus rapidly."
                ),
                rupee_impact=f"Preserves ₹{a2:,.0f} in corpus for 6 additional months",
                difficulty="medium",
                priority="Strongly Recommended",
                risk_solved="corpus_drain",
                impact_score=7,
            ))
    return recs


# ─────────────────────────────────────────────────────────────────────────────
# Price vs delay trade-off (item 22)
# ─────────────────────────────────────────────────────────────────────────────

def _delay_tradeoff_rec(
    req: EvaluationRequest,
    avg_monthly_surplus: float,
) -> Dict[str, Any]:
    """
    When recommending delay, quantify:
      corpus gain from 12 months of surplus savings
      vs expected property price increase at 5% annual appreciation
    Prevents blindly advising delay without acknowledging price risk.
    """
    pd_ = req.property_details
    corpus_gain = avg_monthly_surplus * 12
    price_increase = pd_.base_price * 0.05   # Conservative 5% annual appreciation

    if corpus_gain > price_increase:
        net_benefit = corpus_gain - price_increase
        action = f"Delay purchase by 12 months to build ₹{corpus_gain:,.0f} additional corpus"
        impact = (
            f"Corpus gain ₹{corpus_gain:,.0f} > likely price increase ₹{price_increase:,.0f}. "
            f"Net benefit: ₹{net_benefit:,.0f}."
        )
    else:
        action = "Consider a 6-month delay (not 12) to partially build corpus while limiting price-rise risk"
        corpus_gain_6 = avg_monthly_surplus * 6
        price_increase_6 = pd_.base_price * 0.025
        impact = (
            f"12-month delay: corpus gain ₹{corpus_gain:,.0f} < price rise ₹{price_increase:,.0f}. "
            f"A 6-month delay gains ₹{corpus_gain_6:,.0f} vs ₹{price_increase_6:,.0f} price rise."
        )

    return _rec(
        action=action,
        why="Delay helps only when the corpus benefit outweighs the expected price increase.",
        rupee_impact=impact,
        difficulty="medium",
        priority="Strongly Recommended",
        risk_solved="structural_stress",
        impact_score=6,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Main recommendation builder
# ─────────────────────────────────────────────────────────────────────────────

def _tenure_optimization_rec(
    total_loan: float,
    interest_rate: float,
    current_tenure: int,
    current_emi: float,
    current_surplus: float,
    min_safe_surplus: float,
) -> Optional[Dict[str, Any]]:
    """GAP 6: Recommend tenure extension if EMI reduction brings surplus to safe zone."""
    if total_loan <= 0 or current_tenure >= 30:
        return None
    for extra_years in [5, 10]:
        new_tenure = min(30, current_tenure + extra_years)
        new_emi = _emi(total_loan, interest_rate, new_tenure)
        saving = current_emi - new_emi
        new_surplus = current_surplus + saving
        extra_interest = (new_emi * new_tenure * 12) - (current_emi * current_tenure * 12)
        if saving > 2_000 and new_surplus >= min_safe_surplus:
            return _rec(
                action=f"Extend loan tenure by {extra_years} years (to {new_tenure} years)",
                why=(
                    f"Reduces monthly EMI by ₹{saving:,.0f}/month and improves surplus "
                    f"from ₹{current_surplus:,.0f} to ₹{new_surplus:,.0f}/month."
                ),
                rupee_impact=(
                    f"EMI drops from ₹{current_emi:,.0f} to ₹{new_emi:,.0f}/month. "
                    f"Note: adds ₹{max(0.0, extra_interest):,.0f} in total interest."
                ),
                difficulty="easy",
                priority="Strongly Recommended",
                risk_solved="low_surplus",
                impact_score=7,
            )
    return None


def _interiors_cap_rec(pd_, journey, possession_m: int) -> Optional[Dict[str, Any]]:
    """GAP 6: Recommend interiors tier downgrade if corpus at possession is tight."""
    tiers = {"premium": 0.10, "moderate": 0.065, "basic": 0.04}
    current_rate = tiers.get(pd_.interiors_mode)
    if not current_rate:
        return None
    cheaper = {"premium": ("moderate", 0.065), "moderate": ("basic", 0.04)}
    if pd_.interiors_mode not in cheaper:
        return None
    next_tier, next_rate = cheaper[pd_.interiors_mode]
    current_interiors = pd_.base_price * current_rate
    next_interiors    = pd_.base_price * next_rate
    saving = current_interiors - next_interiors
    possession_data = next((p for p in journey if p["month"] == possession_m), None)
    if not possession_data:
        return None
    corpus_at_poss = possession_data["liquid_corpus_remaining"]
    if corpus_at_poss > current_interiors * 2:
        return None
    return _rec(
        action=f"Cap interiors at '{next_tier}' instead of '{pd_.interiors_mode}'",
        why=(
            f"Corpus at possession is ₹{corpus_at_poss:,.0f}. "
            f"Downgrading interiors from {pd_.interiors_mode} (₹{current_interiors:,.0f}) "
            f"to {next_tier} (₹{next_interiors:,.0f}) preserves ₹{saving:,.0f}."
        ),
        rupee_impact=f"Saves ₹{saving:,.0f} at possession",
        difficulty="medium",
        priority="Strongly Recommended",
        risk_solved="interiors_gap",
        impact_score=6,
    )


def _rent_overlap_saving_rec(fc, journey, possession_m: int) -> Optional[Dict[str, Any]]:
    """GAP 6: Compute exact rent savings if rent+EMI overlap is reduced to 1 month."""
    if fc.rent_overlap_months <= 1:
        return None
    months_to_save = fc.rent_overlap_months - 1
    rent_saving = fc.current_monthly_rent * months_to_save
    overlap_phases = [
        p for p in journey
        if possession_m <= p["month"] < possession_m + fc.rent_overlap_months
    ]
    if not overlap_phases:
        return None
    worst_overlap = min(overlap_phases, key=lambda p: p["surplus"])
    return _rec(
        action=f"Reduce rent+EMI overlap from {fc.rent_overlap_months} to 1 month by shifting early",
        why=(
            f"The rent+EMI overlap is your most cash-intensive phase. "
            f"At month {worst_overlap['month']}, surplus drops to ₹{worst_overlap['surplus']:,.0f}."
        ),
        rupee_impact=(
            f"Saves ₹{rent_saving:,.0f} total rent "
            f"(₹{fc.current_monthly_rent:,.0f}/month x {months_to_save} months)"
        ),
        difficulty="medium",
        priority="Must Do" if worst_overlap["surplus"] < 0 else "Strongly Recommended",
        risk_solved="rent_overlap",
        impact_score=8,
    )


def _existing_emi_closure_impact_rec(fc, journey, possession_m: int) -> Optional[Dict[str, Any]]:
    """GAP 6: Show exact surplus improvement if existing EMI closes at or before possession."""
    total_existing = (
        sum(e.emi_amount for e in fc.existing_emi_list) if fc.existing_emi_list
        else fc.existing_emis
    )
    if total_existing <= 0:
        return None
    post_phases = [p for p in journey if p["month"] >= possession_m and p["existing_emi"] > 0]
    if not post_phases:
        return None
    worst_post = min(post_phases, key=lambda p: p["surplus"])
    improved_surplus = worst_post["surplus"] + total_existing
    return _rec(
        action=f"Close existing EMI (₹{total_existing:,.0f}/month) before or at possession",
        why=(
            f"Running existing EMI alongside home loan EMI pushes "
            f"worst-phase surplus to ₹{worst_post['surplus']:,.0f}/month."
        ),
        rupee_impact=(
            f"Frees ₹{total_existing:,.0f}/month; worst surplus improves from "
            f"₹{worst_post['surplus']:,.0f} to ₹{improved_surplus:,.0f}/month"
        ),
        difficulty="medium",
        priority="Must Do" if worst_post["surplus"] < 0 else "Strongly Recommended",
        risk_solved="double_emi",
        impact_score=8,
    )


def build_recommendations(
    req: EvaluationRequest,
    journey: List[Dict[str, Any]],
    verdict: VerdictEnum,
    risks: List[str],
    self_funding_gap: float,
) -> List[Dict[str, Any]]:
    """
    Build ranked, root-cause-driven recommendations.

    Ranking order:
      1. Highest impact on worst stress (by impact_score)
      2. Most relevant to primary stress driver
      3. Easiest to execute given the verdict tier

    Returns max 8 recommendations sorted by impact_score descending.
    """
    recs: List[Dict[str, Any]] = []

    pd_  = req.property_details
    fc   = req.financial_context
    ld   = req.loan_details

    income = fc.monthly_salary + fc.other_monthly_income

    # Compute total loan from journey loan disbursements
    total_loan = sum(
        (s.mixed_loan_amount if s.funding_source == "Mixed"
         else (pd_.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price" else (s.amount or 0)))
        for s in req.payment_journey.steps
        if s.funding_source in ("Loan", "Mixed")
    )

    full_emi = _emi(total_loan, ld.interest_rate, ld.tenure_years) if ld.take_loan and total_loan > 0 else 0.0

    # Find worst phase and identify primary stress drivers
    worst = max(journey, key=lambda p: p["stress_ratio"]) if journey else {}
    drivers = _identify_stress_drivers(worst)
    primary_driver = drivers[0] if drivers else "unknown"

    current_surplus = worst.get("surplus", 0.0)
    pre_emi_driver     = primary_driver == "pre_emi"
    rent_overlap_driver = worst.get("rent", 0) > 0 and worst.get("full_emi", 0) > 0
    existing_emi_driver = worst.get("existing_emi", 0) > 0
    td = req.timeline_details
    if pd_.property_type == "ready_to_move":
        possession_m = 0
    elif td.possession_in_months and td.possession_in_months > 0:
        possession_m = int(td.possession_in_months)
    else:
        possession_m = max((s.timing_months for s in req.payment_journey.steps), default=24)
    possession_m += td.possession_delay_months
    avg_surplus = (
        sum(p["surplus"] for p in journey if p["surplus"] > 0) / max(1, len([p for p in journey if p["surplus"] > 0]))
    )

    # ── RECONSIDER: must-do corrective recs ───────────────────────────────────
    if verdict == VerdictEnum.RECONSIDER:
        if worst.get("surplus", 0) < 0:
            recs.append(_down_payment_rec(total_loan, ld.interest_rate, ld.tenure_years, full_emi, current_surplus))

        if self_funding_gap > 0:
            recs.append(_rec(
                action=f"Secure ₹{self_funding_gap:,.0f} in liquid funds before booking",
                why="Your corpus cannot cover the planned self-funded tranches.",
                rupee_impact=f"Eliminates ₹{self_funding_gap:,.0f} funding gap",
                difficulty="hard", priority="Must Do", risk_solved="self_funding_gap", impact_score=10,
            ))

        recs.append(_rec(
            action=f"Consider a property with 10–15% lower ticket size (₹{pd_.base_price * 0.12:,.0f} reduction)",
            why="The current property creates unmanageable debt at your income level.",
            rupee_impact=(
                f"Reduces loan by ≈₹{total_loan * 0.12:,.0f} and EMI by "
                f"≈₹{full_emi - _emi(total_loan * 0.88, ld.interest_rate, ld.tenure_years):,.0f}/month"
            ),
            difficulty="hard", priority="Must Do", risk_solved="structural_stress", impact_score=8,
        ))

        recs.append(_delay_tradeoff_rec(req, avg_surplus))

    # ── THINK CAREFULLY: conditional proceed-only-if recs ─────────────────────
    elif verdict == VerdictEnum.THINK_CAREFULLY:
        if pre_emi_driver:
            increase_sf = total_loan * 0.15
            rate_m = ld.interest_rate / 12 / 100
            recs.append(_rec(
                action=f"Increase self-funding by ₹{increase_sf:,.0f} to reduce loan disbursement",
                why="Pre-EMI interest is the primary stress driver during construction.",
                rupee_impact=f"Reduces monthly pre-EMI by ≈₹{increase_sf * rate_m:,.0f}",
                difficulty="medium", priority="Must Do", risk_solved="pre_emi_stress", impact_score=8,
            ))

        if rent_overlap_driver and fc.rent_overlap_months > 2:
            recs.append(_rec(
                action=f"Cap rent+EMI overlap to 2 months (currently {fc.rent_overlap_months}m)",
                why="The rent+full-EMI overlap is your most dangerous cash-flow phase.",
                rupee_impact=f"Saves ₹{fc.current_monthly_rent * (fc.rent_overlap_months - 2):,.0f} total overlap rent",
                difficulty="medium", priority="Must Do", risk_solved="rent_overlap", impact_score=8,
            ))

        # GAP 6: Existing EMI closure impact handled by _existing_emi_closure_impact_rec
        if existing_emi_driver and fc.existing_emis > 0:
            existing_emi_total = (
                sum(e.emi_amount for e in fc.existing_emi_list)
                if fc.existing_emi_list else fc.existing_emis
            )
            recs.append(_rec(
                action="Close existing EMI before possession if possible",
                why="Running two EMIs simultaneously at possession severely strains cash flow.",
                rupee_impact=f"Frees ₹{existing_emi_total:,.0f}/month when full home EMI starts",
                difficulty="medium", priority="Strongly Recommended", risk_solved="double_emi", impact_score=7,
            ))

        if fc.salary_growth_percent > 12:
            recs.append(_rec(
                action="Re-test this plan at 8% salary growth",
                why=f"Current affordability depends on {fc.salary_growth_percent:.0f}% growth — verify base case.",
                rupee_impact="Prevents over-reliance on optimistic income projection",
                difficulty="easy", priority="Must Do", risk_solved="growth_assumption", impact_score=6,
            ))

    # ── GOOD TO GO: protect & optimise ────────────────────────────────────────
    if verdict == VerdictEnum.GOOD_TO_GO:
        recs.append(_rec(
            action=f"Keep minimum ₹{income * 3:,.0f} liquid after booking and stamp duty",
            why="Good plans fail when one-time costs unexpectedly drain the emergency buffer.",
            rupee_impact=f"3-month buffer at ₹{income:,.0f}/month income",
            difficulty="easy", priority="Strongly Recommended", risk_solved="buffer_protection", impact_score=6,
        ))

    # ── Universal recs (all verdicts) ─────────────────────────────────────────

    # Interiors gap (common surprise at possession)
    if pd_.interiors_mode == "none" and pd_.property_type == "under_construction":
        recs.append(_rec(
            action=f"Budget ₹{pd_.base_price * 0.065:,.0f} for interiors and move-in (≈6.5% of price)",
            why="Interiors hit at possession — exactly when full EMI starts. Not planning for it is the most common financial surprise.",
            rupee_impact=f"One-time ₹{pd_.base_price * 0.065:,.0f} at possession",
            difficulty="medium", priority="Strongly Recommended", risk_solved="interiors_gap", impact_score=7,
        ))

    # Bonus/ESOP — should not fund monthly survival
    has_bonus = fc.bonus_events or fc.bonus_esop_expected_amount > 0
    if has_bonus:
        recs.append(_rec(
            action="Use bonus/ESOP for corpus building or prepayment — not monthly EMI coverage",
            why="Variable income should never be relied upon to cover recurring obligations.",
            rupee_impact="Protects plan against payout delays or cancellations",
            difficulty="easy", priority="Strongly Recommended", risk_solved="variable_income", impact_score=5,
        ))

    # Loan disbursement component warning (item 26)
    loan_funded_atypical = [
        s for s in req.payment_journey.steps
        if s.funding_source in ("Loan", "Mixed")
        and s.step_type in ("Stamp Duty + Registration", "Other Charges")
        and not s.bank_will_fund
    ]
    if loan_funded_atypical:
        recs.append(_rec(
            action="Confirm with your lender which components are loan-eligible",
            why=(
                f"Stamp duty, registration, and other charges are often not funded by banks. "
                f"You have marked {len(loan_funded_atypical)} such tranche(s) as loan-funded."
            ),
            rupee_impact="Prevents a last-minute self-funding gap at time of payment",
            difficulty="easy", priority="Must Do", risk_solved="loan_component_mismatch", impact_score=8,
        ))

    # Interest rate buffer
    if ld.take_loan and total_loan > 0:
        rate_1pct_impact = total_loan * 0.01 / 12
        recs.append(_rec(
            action=f"Build a buffer for interest rate increases (+1% = ₹{rate_1pct_impact:,.0f}/month extra)",
            why="Home loans are floating-rate. A 1% rate hike is common over a 15-year tenure.",
            rupee_impact=f"₹{rate_1pct_impact:,.0f}/month per 1% rate increase",
            difficulty="easy", priority="Optional", risk_solved="rate_risk", impact_score=4,
        ))

    # Payment bunching
    bunched_recs = _detect_bunched_payments(req)
    recs.extend(bunched_recs)

    # ── GAP 6: Tenure, interiors cap, rent overlap, existing EMI closure ────────
    tenure_rec = _tenure_optimization_rec(
        total_loan, ld.interest_rate, ld.tenure_years, full_emi,
        current_surplus, min_safe_surplus=15_000,
    )
    if tenure_rec:
        recs.append(tenure_rec)

    interiors_rec = _interiors_cap_rec(pd_, journey, possession_m)
    if interiors_rec:
        recs.append(interiors_rec)

    rent_overlap_rec = _rent_overlap_saving_rec(fc, journey, possession_m)
    if rent_overlap_rec:
        recs.append(rent_overlap_rec)

    emi_closure_rec = _existing_emi_closure_impact_rec(fc, journey, possession_m)
    if emi_closure_rec:
        recs.append(emi_closure_rec)

    # ── Sort by impact_score (highest first) and cap at 10 ────────────────────
    recs.sort(key=lambda r: r["impact_score"], reverse=True)
    return recs[:10]


# ─────────────────────────────────────────────────────────────────────────────
# Tax note (secondary to cash flow — item 46)
# ─────────────────────────────────────────────────────────────────────────────

def tax_note(req: EvaluationRequest, monthly_tax_saving: float) -> str:
    fc = req.financial_context
    if fc.tax_regime == "new":
        return (
            "You are on the new tax regime. Home loan deductions (Sec 80C/24b) are not available. "
            "Tax benefit does not apply to this analysis."
        )
    if monthly_tax_saving > 0:
        return (
            f"Under the old tax regime at {fc.tax_slab_percent:.0f}% slab, "
            f"estimated tax relief is ≈₹{monthly_tax_saving:,.0f}/month. "
            "Note: this is an effective-cost offset, not real cash inflow. "
            "Tax benefit is secondary — cash-flow safety is assessed first."
        )
    return "Tax benefit calculation not applicable or minimal for your inputs."


# ─────────────────────────────────────────────────────────────────────────────
# Opportunity cost note (item 17)
# ─────────────────────────────────────────────────────────────────────────────

def opportunity_cost_note(
    req: EvaluationRequest,
    verdict: VerdictEnum,
    peak_outflow: float,
) -> str:
    """
    Triggered only for Think Carefully and Reconsider cases to serve as a
    decision lens — NOT as anti-home-buying advice.
    """
    if verdict in (VerdictEnum.THINK_CAREFULLY, VerdictEnum.RECONSIDER):
        five_yr = peak_outflow * 60
        return (
            f"This decision commits ≈₹{peak_outflow:,.0f}/month at peak. "
            f"Over 5 years, that is ₹{five_yr:,.0f} in cash flow commitment. "
            "Consider whether delaying by 12 months to build a stronger corpus "
            "improves the outcome — factoring in likely property price increase."
        )
    return ""
