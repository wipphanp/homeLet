"""
HomeTruth Decision OS — Pydantic Schemas (v2)

Design principles:
  - All new list-based fields default to [] so existing callers are unaffected (backwards compat).
  - Legacy single-value fields are kept as fallback when lists are empty.
  - Enums are expressed as typed strings (not Python Enum) to stay JSON-serialisation friendly.
  - Output models follow a 5-layer structure to support both free and paid tiers.
  - All monetary amounts are in Indian Rupees (₹).
"""

from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from enum import Enum


# ─────────────────────────────────────────────────────────────────────────────
# Verdict
# ─────────────────────────────────────────────────────────────────────────────

class VerdictEnum(str, Enum):
    GOOD_TO_GO      = "Good to Go"
    THINK_CAREFULLY = "Think Carefully"
    RECONSIDER      = "Reconsider"


# ─────────────────────────────────────────────────────────────────────────────
# Sub-models: reusable building blocks
# ─────────────────────────────────────────────────────────────────────────────

class ExistingEMI(BaseModel):
    """
    Represents a single existing loan obligation.
    Supports modelling closure at different months so the engine can correctly
    free up cash flow when each EMI ends.
    """
    emi_amount: float               = Field(..., description="Monthly EMI amount (₹)")
    remaining_months: int           = Field(..., description="Months remaining on this loan")
    loan_type: str                  = Field("personal", description="personal | car | education | other")
    will_close_early: bool          = Field(False, description="User plans to prepay/close this early")
    # If will_close_early=True, closure happens at min(remaining_months, expected_closure_month)
    expected_closure_month: int     = Field(999, description="Simulation month of planned early closure")


class BonusEvent(BaseModel):
    """
    A single expected lump-sum inflow (bonus, ESOP vesting, RSU, etc.).
    Reliability drives a haircut applied at engine level:
      confirmed → 100%  |  likely → 80%  |  uncertain → 50%
    This prevents unwarranted optimism from uncertain income events.
    """
    amount: float           = Field(..., description="Expected gross amount (₹)")
    expected_month: int     = Field(..., description="Simulation month when inflow is expected")
    source: str             = Field("bonus", description="bonus | esop | rsu | business | family | property_sale")
    # Reliability drives confidence score degradation and engine haircut
    reliability: str        = Field("likely", description="confirmed | likely | uncertain")


class PlannedExpense(BaseModel):
    """
    A future one-time planned expense (car, child education, medical, etc.).
    If this falls within the peak stress window, a risk flag is raised in verdict.
    """
    expense_type: str   = Field("custom", description="child_education | car | medical | business | relocation | family_event | custom")
    amount: float       = Field(..., description="Expected expense amount (₹)")
    expected_month: int = Field(..., description="Simulation month of expense")
    description: str    = Field("", description="Optional user description")


class PlannedPrepayment(BaseModel):
    """
    A planned home loan prepayment.
    At the timing month, outstanding principal is reduced and EMI recalculated
    for the remaining tenure — giving a realistic forward cash-flow picture.
    """
    amount: float                   = Field(..., description="Prepayment amount (₹)")
    timing_month: int               = Field(..., description="Simulation month of prepayment")
    source: str                     = Field("bonus", description="Source of prepayment funds")
    recurring: bool                 = Field(False, description="Repeat at fixed interval?")
    recurring_interval_months: int  = Field(12, description="Interval in months if recurring")


# ─────────────────────────────────────────────────────────────────────────────
# Property Details
# ─────────────────────────────────────────────────────────────────────────────

class PropertyDetails(BaseModel):
    """
    All attributes of the property being evaluated.
    GST applies only to under_construction properties.
    Purpose drives verdict tone and threshold adjustments.
    """
    base_price: float                               = Field(..., description="Base agreement value (₹)")
    property_type: str                              = Field("under_construction", description="under_construction | ready_to_move")
    other_charges: float                            = Field(0.0, description="Club, parking, maintenance corpus (₹)")
    gst_property_rate: float                        = Field(5.0, description="GST % on property price (UC only)")
    gst_other_charges_rate: float                   = Field(18.0, description="GST % on other charges (UC only)")
    stamp_duty_rate: float                          = Field(6.0, description="Stamp duty % on agreement value")
    registration_fee: float                         = Field(40000, description="Fixed registration fee (₹)")
    carpet_area_sqft: Optional[float]               = Field(None, description="Carpet area for maintenance estimate")
    # Interiors: mode drives a % of base_price; custom allows explicit amount
    interiors_mode: str                             = Field("none", description="none | basic | moderate | premium | custom")
    interiors_custom_amount: float                  = Field(0.0, description="Custom interiors amount (₹)")
    # Post-possession recurring ownership costs
    post_possession_maintenance_monthly: float      = Field(0.0, description="Society maintenance/month (₹)")
    post_possession_insurance_monthly: float        = Field(0.0, description="Home insurance spread monthly (₹)")
    post_possession_property_tax_monthly: float     = Field(0.0, description="Property tax spread monthly (₹)")
    # Purpose affects thresholds and recommendation tone
    purpose: str                                    = Field("self_use", description="self_use | investment | upgrade | second_home | family | rental_income | emotional")
    # GAP 10: User-provided expected annual price appreciation for delay trade-off (item 22)
    expected_price_appreciation_percent: float      = Field(5.0, description="Expected annual property price appreciation % (used in delay trade-off calc)")


# ─────────────────────────────────────────────────────────────────────────────
# Financial Context
# ─────────────────────────────────────────────────────────────────────────────

class FinancialContext(BaseModel):
    """
    Complete picture of the user's financial position.

    List-based fields (existing_emi_list, bonus_events, planned_expenses) are
    the preferred way to capture multiple items. Legacy single-value fields
    remain for backwards compatibility — engine falls back to them when lists
    are empty.
    """
    # ── Income ───────────────────────────────────────────────────────────────
    monthly_salary: float
    other_monthly_income: float         = Field(0.0, description="Stable non-salary monthly income (₹)")
    spouse_income: float                = Field(0.0, description="Spouse/co-borrower monthly income (₹)")
    # stable → included 100% | uncertain → 50% haircut | one_time → corpus credit only
    spouse_income_stability: str        = Field("stable", description="stable | uncertain | one_time")

    # ── Existing obligations (new list-based) ─────────────────────────────────
    existing_emi_list: List[ExistingEMI] = Field(default_factory=list,
        description="Preferred: list of existing loan EMIs with end-dates")
    # Legacy fallback — used when existing_emi_list is empty
    existing_emis: float                = Field(0.0, description="Legacy: total existing EMI (₹)")
    existing_emi_end_month: int         = Field(999, description="Legacy: month when existing EMI closes")

    # ── Savings & corpus ─────────────────────────────────────────────────────
    liquid_savings: float               = Field(..., description="Current liquid/easily accessible savings (₹)")
    emergency_buffer_months: str        = Field("3-6 months",
        description="Target buffer: 'Less than 3 months' | '3-6 months' | '6-12 months' | 'More than 12 months'")

    # ── Living expenses ───────────────────────────────────────────────────────
    monthly_living_expenses_percent: float  = Field(35.0, description="Living expenses as % of income")
    # Used for lifestyle compression check — if much higher than assumed %, flag it
    current_actual_monthly_expense: float   = Field(0.0, description="Actual current monthly spend (₹)")

    # ── Rent ─────────────────────────────────────────────────────────────────
    current_monthly_rent: float         = Field(0.0, description="Current rent being paid (₹)")
    rent_after_possession: str          = Field("stops", description="stops | same | reduces")
    rent_reduces_to: float              = Field(0.0, description="Reduced rent amount if 'reduces' (₹)")
    rent_overlap_months: int            = Field(2, description="Months rent continues after possession")

    # ── Income growth & profile ───────────────────────────────────────────────
    salary_growth_percent: float        = Field(0.0, description="Expected annual salary growth %")
    # Drives threshold personalisation: variable/uncertain → stricter limits
    income_stability: str               = Field("stable", description="very_stable | stable | variable | uncertain")
    user_age: int                       = Field(30)
    num_dependents: int                 = Field(0, description="Number of dependents (children + elderly parents)")

    # ── Bonus / ESOP (new list-based) ─────────────────────────────────────────
    bonus_events: List[BonusEvent]      = Field(default_factory=list,
        description="Preferred: list of expected lump-sum inflows with reliability rating")
    # Legacy fallback
    bonus_esop_expected_amount: float   = Field(0.0, description="Legacy: single bonus/ESOP amount (₹)")
    bonus_esop_expected_month: int      = Field(0, description="Legacy: single bonus/ESOP month")

    # ── Planned future expenses (new list-based) ──────────────────────────────
    planned_expenses: List[PlannedExpense] = Field(default_factory=list,
        description="Preferred: list of future one-time planned expenses")
    # Legacy fallback
    planned_major_expense_type: str     = Field("none")
    planned_major_expense_amount: float = Field(0.0)
    planned_major_expense_month: int    = Field(0)

    # ── Tax ──────────────────────────────────────────────────────────────────
    tax_regime: str                     = Field("old", description="old | new")
    tax_slab_percent: float             = Field(30.0, description="Applicable income tax slab %")
    section_80c_already_exhausted: bool = Field(False)

    # ── Rental income (for investment/rental properties) ──────────────────────
    rental_income_expected: float       = Field(0.0, description="Expected monthly rent from new property (₹)")
    rental_income_start_month: int      = Field(0, description="Month rental income begins")
    # Configurable occupancy — engine uses this instead of a hardcoded 85%
    rental_occupancy_percent: float     = Field(85.0, description="Expected occupancy % (conservative by default)")

    # ── Income shock stress (auto-run at evaluation time) ─────────────────────
    # Engine runs 3 fixed scenarios automatically; these fields allow override
    income_shock_custom_percent: float  = Field(0.0, description="Custom shock: % income drop (0 = use auto scenarios)")
    income_shock_custom_months: int     = Field(0, description="Custom shock: duration in months")


# ─────────────────────────────────────────────────────────────────────────────
# Loan Details
# ─────────────────────────────────────────────────────────────────────────────

class LoanDetails(BaseModel):
    """
    Home loan parameters.
    Stress rate fields drive automatic multi-scenario runs in the stress engine.
    """
    take_loan: bool             = True
    interest_rate: float        = Field(8.5, description="Base home loan interest rate %")
    tenure_years: int           = Field(15, description="Loan tenure in years (1–30)")
    loan_amount: Optional[float]= Field(None, description="Explicit loan amount override (₹)")
    tranche_mode: str           = Field("manual", description="milestone | manual")
    # pre_emi_mode only applies to under_construction; RTM always uses full EMI
    pre_emi_mode: bool          = Field(True, description="True=pre-EMI until possession; False=full EMI from disbursal")
    # Stress test rates — engine auto-runs at base, base+stress_1, base+stress_2
    stress_rate_increase_1: float = Field(1.0, description="First rate stress increment %")
    stress_rate_increase_2: float = Field(2.0, description="Second rate stress increment %")


# ─────────────────────────────────────────────────────────────────────────────
# Payment Journey
# ─────────────────────────────────────────────────────────────────────────────

class PaymentStep(BaseModel):
    """
    A single payment tranche in the home buying journey.

    Mixed funding: user splits tranche into self + loan portions.
    bank_will_fund: engine warns if loan-funded tranche covers stamp/GST/registration
    which banks may not fund.
    schedule_type: time_linked payments leave corpus early vs construction_linked
    which may move with builder progress.
    """
    step_type: str                  # Token | Agreement Stage | Construction Tranche | Stamp Duty + Registration | Other Charges | Possession Payment | Interiors
    funding_source: str             # Self | Loan | Mixed
    value_type: str                 # % of Property Price | Fixed Amount
    percent: Optional[float]        = None
    amount: Optional[float]         = None
    timing_months: int              = 0
    # Source of self-funded portion — drives corpus feasibility and confidence scoring
    self_funding_source: str        = Field("savings",
        description="savings | fd | mutual_fund | bonus | esop | family | property_sale | future_savings | uncertain")
    # Mixed funding split
    mixed_self_amount: float        = 0.0
    mixed_loan_amount: float        = 0.0
    # Whether user has confirmed bank will fund this component
    bank_will_fund: bool            = Field(True,
        description="False triggers warning for stamp/GST/registration components")
    # Payment schedule type — time_linked creates early corpus drain for UC properties
    schedule_type: str              = Field("time_linked",
        description="time_linked | construction_linked | possession_linked")


class PaymentJourney(BaseModel):
    steps: List[PaymentStep]


# ─────────────────────────────────────────────────────────────────────────────
# Timeline Details
# ─────────────────────────────────────────────────────────────────────────────

class TimelineDetails(BaseModel):
    possession_month: int
    possession_year: int
    possession_in_months: int                  = Field(24, description="Months from today to possession (UC) or 0 for RTM")
    # Delay scenario baked into the base run; stress engine runs additional delay scenarios
    possession_delay_months: int                = Field(0, description="0 | 6 | 12 | 24")
    interiors_months_after_possession: int      = Field(2, description="Months after possession when interiors cost hits")


# ─────────────────────────────────────────────────────────────────────────────
# Full Evaluation Request
# ─────────────────────────────────────────────────────────────────────────────

class EvaluationRequest(BaseModel):
    """
    Top-level request model.
    output_tier controls how much of the result is returned (free vs paid).
    analysis_id enables save/resume — None means a fresh evaluation.
    prepayments are applied mid-simulation to recalculate EMI.
    """
    property_details: PropertyDetails
    financial_context: FinancialContext
    loan_details: LoanDetails
    payment_journey: PaymentJourney
    timeline_details: TimelineDetails
    prepayments: List[PlannedPrepayment]    = Field(default_factory=list)
    # "free" returns summary; "paid" returns full journey, scenarios, comparison
    output_tier: str                        = Field("free", description="free | paid")
    # Set by client on resume — server re-runs with stored inputs
    analysis_id: Optional[str]             = Field(None, description="UUID for save/resume")


class EvaluationComparisonRequest(BaseModel):
    """
    Runs the full evaluation engine independently for two properties
    and produces a structured diff. The cheaper property is not always safer.
    """
    property_a: EvaluationRequest
    property_b: EvaluationRequest


# ─────────────────────────────────────────────────────────────────────────────
# Output Sub-models: 5-Layer Structure (item 38)
# ─────────────────────────────────────────────────────────────────────────────

class Layer1Verdict(BaseModel):
    """Layer 1: The verdict and a single honest sentence explaining it."""
    verdict: VerdictEnum
    one_line_reason: str


class Layer2PeakStress(BaseModel):
    """Layer 2: The specific worst month — exact numbers, no averages."""
    worst_phase_label: str
    worst_month: int
    income_at_worst: float
    outflow_at_worst: float
    surplus_at_worst: float
    stress_ratio: float


class Layer3Journey(BaseModel):
    """Layer 3: High-level narrative of the full affordability journey."""
    phase_labels: List[str]         # e.g. ["Early (stable)", "Mid (pre-EMI builds)", "Peak Stress (Month 24)", "Stabilisation"]
    phase_summaries: List[str]      # One sentence per phase


class Layer4WhyVerdict(BaseModel):
    """Layer 4: Top reasons for the verdict — max 3, specific with ₹ amounts."""
    top_reasons: List[str]


class Layer5WhatToDo(BaseModel):
    """Layer 5: Actionable output — ranked recommendations + conditions."""
    recommendations: List[Dict[str, Any]]
    can_proceed_if: List[str]
    hard_gates: List[str]


# ─────────────────────────────────────────────────────────────────────────────
# Stress Scenario Output
# ─────────────────────────────────────────────────────────────────────────────

class StressScenarioResult(BaseModel):
    """
    Result of a single stress scenario run (rate shock, delay, income shock).
    verdict_would_be shows how verdict changes under stress.
    key_change is a human-readable one-liner for the UI.
    """
    scenario_name: str
    scenario_params: Dict[str, Any]
    worst_stress_ratio: float
    worst_surplus: float
    buffer_at_worst: float
    verdict_would_be: VerdictEnum
    # Whether the verdict is different from the base case
    verdict_changes: bool
    key_change: str                 # e.g. "EMI rises by ₹8,200/month; verdict shifts to Think Carefully"


# ─────────────────────────────────────────────────────────────────────────────
# Comparison Output
# ─────────────────────────────────────────────────────────────────────────────

class PropertyComparisonSummary(BaseModel):
    """
    Structured diff between two property evaluations.
    Comparison is on worst-phase safety, not price — a cheaper property with
    front-loaded payments may be more dangerous than a pricier one.
    """
    safer_property: str             # "A" | "B" | "Similar"
    key_differences: List[str]      # Human-readable diff lines
    metric_table: Dict[str, Dict[str, Any]]  # {metric: {a: val, b: val, winner: "A"/"B"}}


# ─────────────────────────────────────────────────────────────────────────────
# Recommendation
# ─────────────────────────────────────────────────────────────────────────────

class Recommendation(BaseModel):
    action: str
    why: str
    rupee_impact: str
    difficulty: str     # easy | medium | hard
    priority: str       # Must Do | Strongly Recommended | Optional
    risk_solved: str    # maps to stress driver: pre_emi | rent | existing_emi | corpus | etc.


# ─────────────────────────────────────────────────────────────────────────────
# Full Evaluation Result
# ─────────────────────────────────────────────────────────────────────────────

class EvaluationResult(BaseModel):
    """
    Complete evaluation output.
    5-layer structure (layers 1–5) provides the primary UX output.
    Detailed fields below support the paid tier and PDF report.
    Legacy fields kept for backwards compatibility with existing API consumers.
    """
    # ── 5-layer structured output ─────────────────────────────────────────────
    layer1: Layer1Verdict
    layer2: Layer2PeakStress
    layer3: Layer3Journey
    layer4: Layer4WhyVerdict
    layer5: Layer5WhatToDo

    # ── Core verdict (also exposed at top level for easy access) ──────────────
    total_cost: float
    cost_breakdown: Dict[str, float]
    verdict: VerdictEnum
    verdict_explanation: str

    # ── Stress summary ────────────────────────────────────────────────────────
    worst_phase: Optional[Dict[str, Any]]
    worst_stress_ratio: float
    worst_surplus: float
    stress_duration_months: int
    is_sustained_stress: bool           # True if consecutive stress > 3 months

    # ── Phase journey (full month-by-month) ───────────────────────────────────
    phase_journey: List[Dict[str, Any]]

    # ── GAP 7: Payment coverage ───────────────────────────────────────────────
    payment_coverage_percent: float         = Field(0.0, description="Total planned payments / total obligation × 100")
    # below_99 | small_gap | good | extra_buffer
    payment_coverage_status: str            = Field("", description="Coverage tier: below_99 | small_gap | good | extra_buffer")

    # ── GAP 3: Bank eligibility note ──────────────────────────────────────────
    bank_eligibility_note: str              = Field("", description="Contrast between bank FOIR eligibility and HomeTruth cash-flow verdict")

    # ── GAP 4: Rent+EMI overlap danger ────────────────────────────────────────
    rent_overlap_danger: Dict[str, Any]     = Field(default_factory=dict, description="Rent+EMI overlap analysis: is_dangerous, months, extra_burden, stress_ratio")

    # ── Buffer journey at key milestones ──────────────────────────────────────
    emergency_buffer_journey: List[Dict[str, Any]]

    # ── Corpus & liquidity ────────────────────────────────────────────────────
    savings_after_purchase: float
    self_funding_gap: float
    # Per-tranche corpus feasibility gaps (item 4)
    corpus_feasibility_gaps: List[Dict[str, Any]]

    # ── Warnings ─────────────────────────────────────────────────────────────
    lifestyle_compression_warning: bool
    salary_growth_realistic: bool
    input_quality_warnings: List[str]

    # ── Explainability ────────────────────────────────────────────────────────
    reasoning: List[str]
    risks: List[str]
    recommendations_ranked: List[Dict[str, Any]]
    can_proceed_if: List[str]
    hard_gates: List[str]

    # ── Confidence ────────────────────────────────────────────────────────────
    confidence_level: str           # High | Medium | Low
    confidence_reasons: List[str]

    # ── Loan summary ─────────────────────────────────────────────────────────
    loan_summary: Dict[str, float]

    # ── Stress tests (auto-run scenarios) ─────────────────────────────────────
    stress_test: Dict[str, float]
    stress_scenarios: List[StressScenarioResult]

    # ── Tax ───────────────────────────────────────────────────────────────────
    tax_benefits: Dict[str, float]
    tax_note: str

    # ── Opportunity cost & decision support ───────────────────────────────────
    opportunity_cost_note: str

    # ── Payment timeline preview ──────────────────────────────────────────────
    timeline_preview: List[Dict[str, str]]

    # ── Save/resume ──────────────────────────────────────────────────────────
    analysis_id: Optional[str]          = None
    recalculated_from_saved: bool       = False

    # ── Legacy fields (kept for backwards compatibility) ──────────────────────
    cash_flow_series: List[Dict[str, float]]
    score: float
    monthly_outflow_peak: float
    recommendations: List[str]
