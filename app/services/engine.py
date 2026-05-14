"""
HomeTruth Decision OS — Month-by-Month Cash-Flow Simulation Engine (v2)

Design principles:
  - Pure function: no side effects, fully deterministic given same inputs.
  - Stateless and cloud-scalable: safe for concurrent execution in any serverless/container env.
  - Legacy backwards-compat: falls back to single-value fields when list fields are empty.
  - All monetary values in Indian Rupees (₹).

Key simulation loop:
  For every month 0 → end_month:
    1. Compute income (with growth + spouse haircut)
    2. Deduct existing EMIs (each with own end-date)
    3. Deduct rent (before/during/after possession per overlap config)
    4. Compute pre-EMI or full EMI on cumulative loan disbursed
    5. Apply one-time self-funded payments (tranches, interiors, planned expenses)
    6. Credit bonus/ESOP (with reliability haircut)
    7. Apply prepayments (reduce outstanding principal, recalculate EMI)
    8. Track corpus and buffer at every month
"""

from __future__ import annotations

from typing import List, Dict, Any, Tuple, Optional

from app.models.schemas.evaluation import (
    EvaluationRequest,
    ExistingEMI,
    BonusEvent,
    PlannedPrepayment,
)


# ─────────────────────────────────────────────────────────────────────────────
# Pure math helpers
# ─────────────────────────────────────────────────────────────────────────────

def _emi(principal: float, annual_rate: float, years: int) -> float:
    """Standard reducing-balance EMI formula. Returns 0 for non-positive inputs."""
    if principal <= 0 or annual_rate <= 0 or years <= 0:
        return 0.0
    r = annual_rate / 12 / 100
    n = years * 12
    return principal * r * ((1 + r) ** n) / (((1 + r) ** n) - 1)


def _interiors_amount(base_price: float, mode: str, custom: float) -> float:
    """
    Interiors cost estimate by tier.
    basic=4%, moderate=6.5%, premium=10% of base_price.
    """
    tiers = {"basic": 0.04, "moderate": 0.065, "premium": 0.10}
    if mode == "custom":
        return max(0.0, custom)
    return base_price * tiers.get(mode, 0.0)


def _maintenance_estimate(carpet_sqft: Optional[float], mode: str) -> float:
    """
    Carpet-area based maintenance estimate (item 55).
    Rates per sqft: basic=₹5, moderate=₹8, premium=₹15.
    Returns 0 if carpet area not provided.
    """
    if not carpet_sqft:
        return 0.0
    rate = {"basic": 5, "moderate": 8, "premium": 15}.get(mode, 8)
    return carpet_sqft * rate


# ─────────────────────────────────────────────────────────────────────────────
# Bank-type tranche schedules
# ─────────────────────────────────────────────────────────────────────────────

# Default tranche schedules by bank type.
# Based on common disbursement patterns across Indian lenders (2024-25):
#
# Nationalised banks (SBI, PNB, BOB, Canara, Union):
#   6 tranches — conservative, milestone-linked, most common pattern.
#   Booking 10% → Foundation 15% → Plinth 15% → Slab 20% → Brickwork 20% → Possession 20%
#
# Private banks (HDFC, ICICI, Axis, Kotak):
#   4 tranches — fewer but larger disbursements, faster processing.
#   Booking 15% → Structure 30% → Finishing 30% → Possession 25%
#
# Housing Finance Companies (LIC HFL, Bajaj HF, PNB Housing, Tata Capital):
#   5 tranches — middle ground, slightly front-loaded.
#   Booking 10% → Foundation 20% → Slab 25% → Finishing 25% → Possession 20%

_BANK_TRANCHE_SCHEDULES = {
    "nationalised": {
        "label": "Nationalised Bank (SBI/PNB/BOB)",
        "count": 6,
        "milestones": [
            {"label": "Booking / Agreement",    "timing_pct": 0.00, "disburse_pct": 10},
            {"label": "Foundation",             "timing_pct": 0.17, "disburse_pct": 15},
            {"label": "Plinth Level",           "timing_pct": 0.33, "disburse_pct": 15},
            {"label": "Slab / Roof",            "timing_pct": 0.50, "disburse_pct": 20},
            {"label": "Brickwork / Plaster",    "timing_pct": 0.67, "disburse_pct": 20},
            {"label": "Finishing / Possession", "timing_pct": 1.00, "disburse_pct": 20},
        ],
    },
    "private": {
        "label": "Private Bank (HDFC/ICICI/Axis)",
        "count": 4,
        "milestones": [
            {"label": "Booking / Agreement",    "timing_pct": 0.00, "disburse_pct": 15},
            {"label": "Structure Complete",     "timing_pct": 0.40, "disburse_pct": 30},
            {"label": "Finishing Stage",        "timing_pct": 0.70, "disburse_pct": 30},
            {"label": "Possession",             "timing_pct": 1.00, "disburse_pct": 25},
        ],
    },
    "hfc": {
        "label": "Housing Finance Co (LIC HFL/Bajaj/PNB Housing)",
        "count": 5,
        "milestones": [
            {"label": "Booking / Agreement",    "timing_pct": 0.00, "disburse_pct": 10},
            {"label": "Foundation",             "timing_pct": 0.20, "disburse_pct": 20},
            {"label": "Slab / Roof",            "timing_pct": 0.45, "disburse_pct": 25},
            {"label": "Finishing Stage",        "timing_pct": 0.70, "disburse_pct": 25},
            {"label": "Possession",             "timing_pct": 1.00, "disburse_pct": 20},
        ],
    },
}


def get_tranche_schedule(loan_details, possession_months: int) -> list:
    """
    Build the tranche disbursement schedule based on bank_type, tranche_count,
    or custom_tranche_percentages.

    Returns list of dicts: [{month: int, percent: float, label: str}, ...]

    Priority:
      1. custom_tranche_percentages (if provided and valid) — user full control
      2. tranche_count (if provided) — evenly distributes across N tranches
      3. bank_type — uses the predefined schedule for that bank category
      4. fallback — nationalised bank (6 tranches)
    """
    m_total = max(1, int(possession_months))

    # Priority 1: Custom percentages
    custom_pcts = loan_details.custom_tranche_percentages
    if custom_pcts and isinstance(custom_pcts, list) and len(custom_pcts) >= 2:
        # Validate they sum to ~100
        total_pct = sum(custom_pcts)
        if 98 <= total_pct <= 102:
            n = len(custom_pcts)
            schedule = []
            for i, pct in enumerate(custom_pcts):
                timing = 0.0 if i == 0 else (i / (n - 1)) if n > 1 else 1.0
                month = int(round(m_total * timing))
                schedule.append({
                    "month": month,
                    "percent": pct / 100.0,
                    "label": f"Tranche {i+1}" if i > 0 and i < n-1 else ("Booking" if i == 0 else "Possession"),
                })
            return schedule

    # Priority 2: tranche_count (evenly distributed)
    tranche_count = loan_details.tranche_count
    if tranche_count and isinstance(tranche_count, int) and 3 <= tranche_count <= 10:
        n = tranche_count
        pct_each = 100.0 / n
        schedule = []
        for i in range(n):
            timing = 0.0 if i == 0 else (i / (n - 1))
            month = int(round(m_total * timing))
            label = "Booking" if i == 0 else ("Possession" if i == n-1 else f"Tranche {i+1}")
            schedule.append({
                "month": month,
                "percent": pct_each / 100.0,
                "label": label,
            })
        return schedule

    # Priority 3: bank_type
    bank_type = getattr(loan_details, 'bank_type', 'nationalised') or 'nationalised'
    bank_config = _BANK_TRANCHE_SCHEDULES.get(bank_type, _BANK_TRANCHE_SCHEDULES["nationalised"])

    schedule = []
    for ms in bank_config["milestones"]:
        month = int(round(m_total * ms["timing_pct"]))
        schedule.append({
            "month": month,
            "percent": ms["disburse_pct"] / 100.0,
            "label": ms["label"],
        })
    return schedule



# ─────────────────────────────────────────────────────────────────────────────
# Bonus/ESOP reliability haircut
# ─────────────────────────────────────────────────────────────────────────────

_RELIABILITY_HAIRCUT = {
    "confirmed": 1.00,
    "likely":    0.80,
    "uncertain": 0.50,
}


def _resolve_bonus_credits(fc) -> Dict[int, float]:
    """
    Build a month → discounted bonus credit map.

    Prefers bonus_events list. Falls back to legacy single-value fields.
    Applies reliability-based haircut so uncertain income does not
    create false comfort in the simulation.
    """
    credits: Dict[int, float] = {}

    if fc.bonus_events:
        for event in fc.bonus_events:
            haircut = _RELIABILITY_HAIRCUT.get(event.reliability, 0.80)
            credits[event.expected_month] = (
                credits.get(event.expected_month, 0.0) + event.amount * haircut
            )
    elif fc.bonus_esop_expected_amount > 0:
        # Legacy fallback — treat as "likely"
        credits[fc.bonus_esop_expected_month] = fc.bonus_esop_expected_amount * 0.80

    return credits


def _resolve_planned_expenses(fc) -> Dict[int, float]:
    """
    Build a month → planned expense map.
    Prefers planned_expenses list; falls back to legacy fields.
    """
    expenses: Dict[int, float] = {}

    if fc.planned_expenses:
        for exp in fc.planned_expenses:
            expenses[exp.expected_month] = (
                expenses.get(exp.expected_month, 0.0) + exp.amount
            )
    elif fc.planned_major_expense_amount > 0:
        expenses[fc.planned_major_expense_month] = fc.planned_major_expense_amount

    return expenses


def _resolve_existing_emi_at_month(fc, month: int) -> float:
    """
    Return total existing EMI burden at simulation month `month`.

    Prefers existing_emi_list (supports per-loan closure months).
    Falls back to legacy single-value fields.

    Corner case: early closure may require a lump-sum prepayment — that is
    handled separately in the one-time payments map (see _build_emi_closure_lumpsum).
    """
    if fc.existing_emi_list:
        total = 0.0
        for loan in fc.existing_emi_list:
            # Determine effective closure month
            if loan.will_close_early:
                closure = min(loan.remaining_months, loan.expected_closure_month)
            else:
                closure = loan.remaining_months
            if month < closure:
                total += loan.emi_amount
        return total
    else:
        # Legacy path
        return fc.existing_emis if month < fc.existing_emi_end_month else 0.0


def _build_emi_closure_lumpsum(fc) -> Dict[int, float]:
    """
    If a user plans to close an existing EMI early, there may be a
    prepayment lump-sum at that month. This is an optional feature:
    only triggered when `will_close_early=True` and the corpus is being tracked.

    NOTE: We do NOT auto-compute the outstanding principal of existing loans
    (that would require full amortization — explicitly out of scope in v1).
    This is a placeholder for future extension.
    """
    # Out of scope for v1 — existing loan outstanding not computed
    return {}


# ─────────────────────────────────────────────────────────────────────────────
# Prepayment tracker
# ─────────────────────────────────────────────────────────────────────────────

class _PrepaymentTracker:
    """
    Tracks outstanding principal and applies prepayments mid-simulation.
    At each prepayment month, outstanding principal is reduced and full_emi
    is recalculated for the remaining tenure — giving a realistic forward view.

    Explicitly does NOT produce a full amortization schedule (item 40 out of scope).
    """

    def __init__(
        self,
        principal: float,
        annual_rate: float,
        tenure_years: int,
        prepayments: List[PlannedPrepayment],
    ):
        self.outstanding = principal
        self.annual_rate = annual_rate
        self.tenure_years = tenure_years
        self.total_months = tenure_years * 12
        self.month_started = 0          # month when full EMI began
        self.current_emi = _emi(principal, annual_rate, tenure_years)

        # Build prepayment schedule (recurring events are expanded)
        self._schedule: Dict[int, float] = {}
        for pp in prepayments:
            months = [pp.timing_month]
            if pp.recurring:
                m = pp.timing_month + pp.recurring_interval_months
                while m <= tenure_years * 12:
                    months.append(m)
                    m += pp.recurring_interval_months
            for mo in months:
                self._schedule[mo] = self._schedule.get(mo, 0.0) + pp.amount

    def apply_month(self, month: int, emi_start_month: int) -> float:
        """
        Apply interest reduction for one month, then apply any prepayment.
        Returns the current full_emi to use for this month.
        """
        if self.outstanding <= 0:
            return 0.0

        months_elapsed = month - emi_start_month

        # Apply prepayment if scheduled for this month
        if month in self._schedule:
            prepay = min(self._schedule[month], self.outstanding)
            self.outstanding -= prepay
            if self.outstanding <= 0:
                self.outstanding = 0.0
                self.current_emi = 0.0
                return 0.0

            # Recalculate EMI for remaining tenure
            remaining_months = self.total_months - months_elapsed
            if remaining_months > 0:
                remaining_years = remaining_months / 12
                self.current_emi = _emi(self.outstanding, self.annual_rate, remaining_years)
            else:
                self.current_emi = 0.0

        return self.current_emi


# ─────────────────────────────────────────────────────────────────────────────
# One-time payments map builder
# ─────────────────────────────────────────────────────────────────────────────

def _build_one_time_maps(
    req: EvaluationRequest,
    possession_sim_m: int,
) -> Tuple[Dict[int, float], Dict[int, float]]:
    """
    Build two maps from the payment journey steps:
      one_time[month] → self-funded cash out at that month
      loan_disb[month] → loan disbursed at that month

    Also handles:
      - Interiors one-time cost at possession + delay
      - Mixed funding (split into self + loan portions)
      - GST applied only to under_construction properties
    """
    pd = req.property_details
    pj = req.payment_journey
    td = req.timeline_details

    one_time: Dict[int, float] = {}
    loan_disb: Dict[int, float] = {}

    stamp_duty_total = pd.base_price * (pd.stamp_duty_rate / 100) + pd.registration_fee

    has_explicit_loan_steps = any(
        (s.funding_source == "Loan")
        or (s.funding_source == "Mixed" and (s.mixed_loan_amount or 0) > 0)
        for s in pj.steps
    )

    if (
        pd.property_type == "ready_to_move"
        and req.loan_details.take_loan
        and req.loan_details.loan_amount
        and req.loan_details.loan_amount > 0
        and not has_explicit_loan_steps
    ):
        loan_disb[0] = float(req.loan_details.loan_amount)

    if (
        pd.property_type == "under_construction"
        and req.loan_details.take_loan
        and req.loan_details.tranche_mode == "milestone"
        and req.loan_details.loan_amount
        and req.loan_details.loan_amount > 0
        and not has_explicit_loan_steps
    ):
        loan_amount = float(req.loan_details.loan_amount)
        m_total = max(1, int(possession_sim_m))

        # Use bank-type configurable tranche schedule
        schedule = get_tranche_schedule(req.loan_details, m_total)
        for tranche in schedule:
            mo = tranche["month"]
            pct = tranche["percent"]
            loan_disb[mo] = loan_disb.get(mo, 0.0) + loan_amount * pct

    for step in pj.steps:
        m = 0 if pd.property_type == "ready_to_move" else int(step.timing_months)

        # Determine base amount and GST
        if step.step_type == "Stamp Duty + Registration":
            base = stamp_duty_total
            gst = 0.0  # Stamp duty has no GST
        elif step.value_type == "% of Property Price":
            base = pd.base_price * (float(step.percent or 0) / 100)
            gst = (
                base * (pd.gst_property_rate / 100)
                if pd.property_type == "under_construction"
                else 0.0
            )
        else:
            base = float(step.amount or 0)
            gst = (
                base * (pd.gst_other_charges_rate / 100)
                if step.step_type == "Other Charges" and pd.property_type == "under_construction"
                else 0.0
            )

        total = base + gst

        # Route to self-funded or loan maps
        if step.funding_source == "Loan":
            loan_disb[m] = loan_disb.get(m, 0.0) + total
        elif step.funding_source == "Mixed":
            # Only loan portion drives pre-EMI; self portion hits corpus
            one_time[m] = one_time.get(m, 0.0) + step.mixed_self_amount
            loan_disb[m] = loan_disb.get(m, 0.0) + step.mixed_loan_amount
        else:
            # "Self" funded
            one_time[m] = one_time.get(m, 0.0) + total

    # Interiors: one-time cost at possession + interiors delay
    interiors = _interiors_amount(pd.base_price, pd.interiors_mode, pd.interiors_custom_amount)
    if interiors > 0:
        interiors_month = possession_sim_m + td.interiors_months_after_possession
        one_time[interiors_month] = one_time.get(interiors_month, 0.0) + interiors

    # TDS under Section 194-IA: 1% of base price for properties > ₹50L
    # This is a self-funded cash outflow at booking (month 0) — buyer deposits with govt
    if pd.base_price > 5_000_000 and getattr(pd, 'include_tds', True):
        tds_rate = getattr(pd, 'tds_rate_percent', 1.0)
        tds_amount = pd.base_price * (tds_rate / 100)
        one_time[0] = one_time.get(0, 0.0) + tds_amount

    return one_time, loan_disb


# ─────────────────────────────────────────────────────────────────────────────
# Main simulation engine
# ─────────────────────────────────────────────────────────────────────────────

def build_phase_journey(
    req: EvaluationRequest,
) -> Tuple[List[Dict[str, Any]], float, Dict[int, float]]:
    """
    Simulate monthly cash flow from month 0 through possession + rent_overlap + 24 months.

    Returns:
        journey: list of per-month dicts (phase_label, income, rent, EMIs, surplus, corpus, buffer…)
        final_corpus: remaining liquid corpus at end of simulation
        loan_disb: month → loan disbursed map (used by evaluator for total loan calc)

    Scalability note:
        This is a pure, stateless function — safe for parallel execution.
        No database calls, no I/O. Can be run in Lambda/Cloud Run without modification.
    """
    pd_det = req.property_details
    fc     = req.financial_context
    ld     = req.loan_details
    td     = req.timeline_details

    # ── Determine possession simulation month ─────────────────────────────────
    # Possession = latest payment tranche timing + any delay
    if pd_det.property_type == "ready_to_move":
        possession_sim_m = 0
    elif td.possession_in_months and td.possession_in_months > 0:
        possession_sim_m = int(td.possession_in_months)
    elif req.payment_journey.steps:
        possession_sim_m = max(s.timing_months for s in req.payment_journey.steps)
    else:
        possession_sim_m = 24
    possession_sim_m += td.possession_delay_months

    end_month = possession_sim_m + fc.rent_overlap_months + 24

    # ── Build payment maps ────────────────────────────────────────────────────
    one_time, loan_disb = _build_one_time_maps(req, possession_sim_m)

    # ── Resolve income supplementary maps ─────────────────────────────────────
    bonus_credits   = _resolve_bonus_credits(fc)
    planned_expenses = _resolve_planned_expenses(fc)

    # ── Loan setup ────────────────────────────────────────────────────────────
    total_loan = sum(loan_disb.values())
    monthly_rate = ld.interest_rate / 12 / 100

    # Prepayment tracker handles mid-simulation EMI recalculation
    prepayment_tracker = _PrepaymentTracker(
        principal=total_loan,
        annual_rate=ld.interest_rate,
        tenure_years=ld.tenure_years,
        prepayments=req.prepayments,
    )
    # Base full EMI (may change if prepayments occur)
    full_emi_base = _emi(total_loan, ld.interest_rate, ld.tenure_years) if ld.take_loan else 0.0

    # ── Corpus initialisation ─────────────────────────────────────────────────
    corpus = float(fc.liquid_savings)

    # Spouse "one_time" income: credited to corpus at month 0 only
    if fc.spouse_income > 0 and fc.spouse_income_stability == "one_time":
        corpus += fc.spouse_income

    cumulative_disbursed = 0.0
    emi_start_month: Optional[int] = None   # first month of full EMI
    journey: List[Dict[str, Any]] = []

    for m in range(0, end_month + 1):

        # ── Income for this month ─────────────────────────────────────────────
        growth_factor = (1 + fc.salary_growth_percent / 100) ** (m / 12)
        base_income = (fc.monthly_salary + fc.other_monthly_income) * growth_factor

        # Spouse income based on stability
        if fc.spouse_income_stability == "stable":
            spouse = fc.spouse_income * growth_factor
        elif fc.spouse_income_stability == "uncertain":
            spouse = fc.spouse_income * 0.50  # 50% haircut — conservative
        else:
            spouse = 0.0  # one_time already credited to corpus at month 0

        income = base_income + spouse

        # Rental income (investment/rental properties) with configurable occupancy
        rental = 0.0
        if pd_det.purpose in ("investment", "rental_income") and m >= fc.rental_income_start_month:
            rental = fc.rental_income_expected * (fc.rental_occupancy_percent / 100)

        # ── Existing EMI burden ───────────────────────────────────────────────
        ex_emi = _resolve_existing_emi_at_month(fc, m)

        # ── Rent ─────────────────────────────────────────────────────────────
        if m < possession_sim_m:
            rent = float(fc.current_monthly_rent or 0.0)
        elif m < possession_sim_m + fc.rent_overlap_months:
            # Overlap period — rent may continue or reduce
            if fc.rent_after_possession == "reduces":
                rent = float(fc.rent_reduces_to or 0.0)
            else:
                rent = float(fc.current_monthly_rent or 0.0)
        else:
            # Post-overlap: rent based on user's plan
            if fc.rent_after_possession == "stops":
                rent = 0.0
            elif fc.rent_after_possession == "reduces":
                rent = float(fc.rent_reduces_to or 0.0)
            else:
                rent = float(fc.current_monthly_rent or 0.0)

        # ── Loan disbursement and interest ────────────────────────────────────
        cumulative_disbursed += loan_disb.get(m, 0.0)

        pre_emi = 0.0
        emi_m   = 0.0

        if ld.take_loan and total_loan > 0:
            # Under-construction + pre_emi_mode: interest only before possession
            # Ready-to-move: always full EMI (pre_emi_mode ignored)
            if (
                pd_det.property_type == "under_construction"
                and ld.pre_emi_mode
                and m < possession_sim_m
            ):
                pre_emi = cumulative_disbursed * monthly_rate
            else:
                # Full EMI phase — track start month for prepayment tracker
                if m >= possession_sim_m:
                    if emi_start_month is None:
                        emi_start_month = m
                    emi_m = prepayment_tracker.apply_month(m, emi_start_month)
                elif pd_det.property_type == "ready_to_move":
                    # RTM: full EMI from first disbursement
                    if emi_start_month is None and cumulative_disbursed > 0:
                        emi_start_month = m
                    if emi_start_month is not None:
                        emi_m = prepayment_tracker.apply_month(m, emi_start_month)

        # ── Post-possession ownership costs ───────────────────────────────────
        maint = 0.0
        if m >= possession_sim_m:
            maint = (
                pd_det.post_possession_maintenance_monthly
                + pd_det.post_possession_insurance_monthly
                + pd_det.post_possession_property_tax_monthly
            )
            # Auto-estimate from carpet area if no explicit values provided
            if maint == 0.0 and pd_det.carpet_area_sqft:
                maint = _maintenance_estimate(pd_det.carpet_area_sqft, pd_det.interiors_mode)

        # ── Living expenses (with inflation) ─────────────────────────────────────
        # Living expenses grow with inflation — not tied to salary growth.
        # This prevents false comfort: salary may grow 8% but expenses grow 6%.
        expense_inflation_factor = (1 + fc.living_expense_inflation_percent / 100) ** (m / 12)
        base_living = (fc.monthly_salary + fc.other_monthly_income) * (fc.monthly_living_expenses_percent / 100)
        living = base_living * expense_inflation_factor

        # ── One-time corpus events ─────────────────────────────────────────────
        one_time_out = one_time.get(m, 0.0) + planned_expenses.get(m, 0.0)
        bonus_in     = bonus_credits.get(m, 0.0)

        # Update corpus: credit bonus first, then debit one-time payments
        corpus += bonus_in
        corpus -= one_time_out

        # ── Monthly recurring outflow ─────────────────────────────────────────
        recurring = rent + ex_emi + pre_emi + emi_m + living + maint
        total_out  = recurring + one_time_out

        surplus = income + rental - total_out

        # ── Corpus tracking (accumulate monthly surplus if positive) ──────────
        # Note: surplus already accounts for recurring; we add it to corpus
        # to track cumulative liquidity over time.
        corpus += max(0.0, surplus)

        # ── Stress ratio (recurring only — one-time spikes evaluated separately) ──
        stress_ratio = recurring / income if income > 0 else 999.0

        # ── Emergency buffer: months of recurring outflow the corpus can cover ─
        buffer_m = (corpus / recurring) if recurring > 0 else 999.0

        # ── Phase label ───────────────────────────────────────────────────────
        if m == 0:
            phase_label = "Booking"
        elif m < possession_sim_m:
            phase_label = f"Pre-Possession (m{m})"
        elif m == possession_sim_m:
            phase_label = "Possession"
        elif m < possession_sim_m + fc.rent_overlap_months:
            phase_label = f"Rent+EMI Overlap (m{m})"
        else:
            phase_label = f"Post-Possession (m{m})"

        journey.append({
            "month":                    m,
            "phase_label":             phase_label,
            "income":                  round(income, 0),
            "rental_income":           round(rental, 0),
            "rent":                    round(rent, 0),
            "existing_emi":            round(ex_emi, 0),
            "pre_emi":                 round(pre_emi, 0),
            "full_emi":                round(emi_m, 0),
            "living_expenses":         round(living, 0),
            "maintenance":             round(maint, 0),
            "one_time_payment":        round(one_time_out, 0),
            "bonus_credited":          round(bonus_in, 0),
            "total_outflow":           round(total_out, 0),
            "surplus":                 round(surplus, 0),
            "stress_ratio":            round(stress_ratio, 4),
            "liquid_corpus_remaining": round(max(0.0, corpus), 0),
            "buffer_months":           round(min(buffer_m, 999.0), 1),
            # Flag whether this is a one-time spike or recurring stress
            "is_one_time_spike":       one_time_out > 0 and recurring < income * 0.90,
            # GAP 2: Buffer erosion — how buffer changes when a one-time payment hits
            "buffer_before_payment":   round(min((corpus + one_time_out) / recurring, 999.0) if recurring > 0 else 999.0, 1),
            "buffer_after_payment":    round(min(buffer_m, 999.0), 1),
            "buffer_eroded":           one_time_out > 0,
        })

    return journey, corpus, loan_disb


# ─────────────────────────────────────────────────────────────────────────────
# Corpus feasibility checker (item 4)
# ─────────────────────────────────────────────────────────────────────────────

def check_corpus_feasibility(
    journey: List[Dict[str, Any]],
    req: EvaluationRequest,
) -> List[Dict[str, Any]]:
    """
    GAP 1 — Self-Funding Source Feasibility Check (document §4).

    For each future self-funded tranche, checks:
      1. Whether the projected corpus at that month is sufficient (existing check).
      2. Whether the user can ACCUMULATE enough from monthly surplus (new check).

    Accumulation logic:
        avg_surplus = average positive monthly surplus from month 0 to tranche month
        potential_savings = avg_surplus × months_until_tranche
        available = current_corpus_projected + potential_savings  (conservative: uses only surplus)
        gap = tranche_amount - available
        if gap > 0 → flag as "Future tranche not yet funded"

    Returns list of gap dicts: [{month, shortfall, step_type, source, gap_type}]
    """
    gaps = []
    for step in req.payment_journey.steps:
        if step.funding_source not in ("Self", "Mixed"):
            continue
        if step.timing_months == 0:
            continue  # Upfront payment already validated via liquid_savings

        month_data = next(
            (p for p in journey if p["month"] == step.timing_months), None
        )
        if not month_data:
            continue

        corpus_at_month = month_data["liquid_corpus_remaining"]

        # Determine step self-funded amount
        pd_ = req.property_details
        if step.funding_source == "Mixed":
            step_amount = step.mixed_self_amount
        elif step.value_type == "% of Property Price":
            step_amount = pd_.base_price * (step.percent or 0) / 100
        else:
            step_amount = float(step.amount or 0)

        # Check 1: corpus already negative at this month (original check)
        if corpus_at_month <= 0:
            gaps.append({
                "month":     step.timing_months,
                "shortfall": abs(corpus_at_month),
                "step_type": step.step_type,
                "source":    step.self_funding_source,
                "gap_type":  "corpus_negative",
                "message": (
                    f"Your corpus may be insufficient for the '{step.step_type}' "
                    f"payment at month {step.timing_months}. "
                    f"Consider securing ₹{abs(corpus_at_month):,.0f} "
                    f"through {step.self_funding_source} before this date."
                ),
            })
            continue

        # Check 2: GAP 1 — Accumulation feasibility
        # Can the user actually save enough from surplus to fund this tranche?
        months_ahead = step.timing_months
        surpluses = [p["surplus"] for p in journey if 0 < p["month"] <= months_ahead and p["surplus"] > 0]
        avg_monthly_surplus = sum(surpluses) / max(1, len(surpluses)) if surpluses else 0.0
        potential_savings = avg_monthly_surplus * months_ahead

        # liquid_savings is the starting corpus; add potential savings
        starting_corpus = req.financial_context.liquid_savings
        total_available = starting_corpus + potential_savings

        # Total self-funded obligation up to this tranche
        prior_self_obligations = sum(
            (s.mixed_self_amount if s.funding_source == "Mixed"
             else (pd_.base_price * (s.percent or 0) / 100 if s.value_type == "% of Property Price"
                   else float(s.amount or 0)))
            for s in req.payment_journey.steps
            if s.funding_source in ("Self", "Mixed")
            and s.timing_months <= step.timing_months
        )

        accumulation_gap = total_self_obligation = prior_self_obligations - total_available
        if accumulation_gap > 0:
            gaps.append({
                "month":        step.timing_months,
                "shortfall":    round(accumulation_gap, 0),
                "step_type":    step.step_type,
                "source":       step.self_funding_source,
                "gap_type":     "accumulation_gap",
                "avg_monthly_surplus": round(avg_monthly_surplus, 0),
                "potential_savings":   round(potential_savings, 0),
                "message": (
                    f"Your future self-funded '{step.step_type}' payment of ₹{step_amount:,.0f} "
                    f"at month {step.timing_months} may not be funded. "
                    f"With an average monthly surplus of ₹{avg_monthly_surplus:,.0f}, "
                    f"you can accumulate ₹{potential_savings:,.0f} — "
                    f"but need ₹{accumulation_gap:,.0f} more. "
                    f"Consider securing this through {step.self_funding_source} in advance."
                ),
            })

    return gaps
