"""
HomeTruth Decision OS — Pydantic Schemas (v2)

Design principles:
  - All new list-based fields default to [] so existing callers are unaffected (backwards compat).
  - Legacy single-value fields are kept as fallback when lists are empty.
  - Enums are expressed as typed strings (not Python Enum) to stay JSON-serialisation friendly.
  - Output models follow a 5-layer structure to support both free and paid tiers.
  - All monetary amounts are in Indian Rupees (₹) internally.

Monetary input convention:
  All monetary fields accept rupees as float or int (e.g. 1300000 for ₹13 L).
  Values are always stored and processed as float rupees internally.
  No paise conversion is applied — the frontend and API both use rupees.
"""

from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict, Any, Union
from enum import Enum


# ─────────────────────────────────────────────────────────────────────────────
# Monetary field coercion — always rupees
# ─────────────────────────────────────────────────────────────────────────────

def _to_inr(v: Union[int, float, None]) -> Optional[float]:
    """
    Coerce any numeric monetary input to float rupees.
    Integers and floats are both treated as rupees directly.
    None returns None (field-level default handles the fallback).
    """
    if v is None:
        return None
    return float(v)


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
    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    emi_amount: float               = Field(..., description="Monthly EMI amount (₹ or paise int)")
    remaining_months: int           = Field(..., description="Months remaining on this loan")
    loan_type: str                  = Field("personal", description="personal | car | education | other")
    will_close_early: bool          = Field(False)
    expected_closure_month: int     = Field(999)

    @field_validator("emi_amount", mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else 0.0


class BonusEvent(BaseModel):
    """
    A single expected lump-sum inflow (bonus, ESOP vesting, RSU, etc.).
    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    amount: float           = Field(..., description="Expected gross amount (₹ or paise int)")
    expected_month: int     = Field(..., description="Simulation month when inflow is expected")
    source: str             = Field("bonus", description="bonus | esop | rsu | business | family | property_sale")
    reliability: str        = Field("likely", description="confirmed | likely | uncertain")

    @field_validator("amount", mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else 0.0


class PlannedExpense(BaseModel):
    """
    A future one-time planned expense.
    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    expense_type: str   = Field("custom")
    amount: float       = Field(..., description="Expected expense amount (₹ or paise int)")
    expected_month: int = Field(..., description="Simulation month of expense")
    description: str    = Field("")

    @field_validator("amount", mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else 0.0


class PlannedPrepayment(BaseModel):
    """
    A planned home loan prepayment.
    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    amount: float                   = Field(..., description="Prepayment amount (₹ or paise int)")
    timing_month: int               = Field(..., description="Simulation month of prepayment")
    source: str                     = Field("bonus")
    recurring: bool                 = Field(False)
    recurring_interval_months: int  = Field(12)

    @field_validator("amount", mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Property Details
# ─────────────────────────────────────────────────────────────────────────────

class PropertyDetails(BaseModel):
    """
    All attributes of the property being evaluated.
    GST applies only to under_construction properties.
    Purpose drives verdict tone and threshold adjustments.

    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    base_price: float                               = Field(..., description="Base agreement value (₹ or paise int)")
    property_type: str                              = Field("under_construction", description="under_construction | ready_to_move")
    other_charges: float                            = Field(0.0, description="Club, parking, maintenance corpus (₹ or paise int)")
    gst_property_rate: float                        = Field(5.0, description="GST % on property price (UC only)")
    gst_other_charges_rate: float                   = Field(18.0, description="GST % on other charges (UC only)")
    stamp_duty_rate: float                          = Field(6.0, description="Stamp duty % on agreement value")
    registration_fee: float                         = Field(40000, description="Fixed registration fee (₹ or paise int)")
    carpet_area_sqft: Optional[float]               = Field(None, description="Carpet area for maintenance estimate")
    interiors_mode: str                             = Field("none", description="none | basic | moderate | premium | custom")
    interiors_custom_amount: float                  = Field(0.0, description="Custom interiors amount (₹ or paise int)")
    post_possession_maintenance_monthly: float      = Field(0.0, description="Society maintenance/month (₹ or paise int)")
    post_possession_insurance_monthly: float        = Field(0.0, description="Home insurance spread monthly (₹ or paise int)")
    post_possession_property_tax_monthly: float     = Field(0.0, description="Property tax spread monthly (₹ or paise int)")
    purpose: str                                    = Field("self_use", description="self_use | investment | upgrade | second_home | family | rental_income | emotional")
    expected_price_appreciation_percent: float      = Field(5.0, description="Expected annual property price appreciation %")
    # TDS under Section 194-IA: buyer must deduct 1% on properties > ₹50L
    include_tds: bool                               = Field(True, description="Include TDS (1% of base price) in cost calculation. Mandatory for properties > ₹50L.")
    tds_rate_percent: float                         = Field(1.0, description="TDS rate under Section 194-IA (%)")

    @field_validator("base_price", "other_charges", "registration_fee",
                     "interiors_custom_amount", "post_possession_maintenance_monthly",
                     "post_possession_insurance_monthly", "post_possession_property_tax_monthly",
                     mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else 0.0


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

    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    # ── Income ───────────────────────────────────────────────────────────────
    monthly_salary: float
    other_monthly_income: float         = Field(0.0, description="Stable non-salary monthly income (₹ or paise int)")
    spouse_income: float                = Field(0.0, description="Spouse/co-borrower monthly income (₹ or paise int)")
    spouse_income_stability: str        = Field("stable", description="stable | uncertain | one_time")

    # ── Existing obligations ──────────────────────────────────────────────────
    existing_emi_list: List[ExistingEMI] = Field(default_factory=list)
    existing_emis: float                = Field(0.0, description="Legacy: total existing EMI (₹ or paise int)")
    existing_emi_end_month: int         = Field(999)

    # ── Savings & corpus ─────────────────────────────────────────────────────
    liquid_savings: float               = Field(..., description="Current liquid savings (₹ or paise int)")
    emergency_buffer_months: str        = Field("3-6 months")

    # ── Living expenses ───────────────────────────────────────────────────────
    monthly_living_expenses_percent: float  = Field(35.0)
    current_actual_monthly_expense: float   = Field(0.0, description="Actual current monthly spend (₹ or paise int)")

    # ── Rent ─────────────────────────────────────────────────────────────────
    current_monthly_rent: float         = Field(0.0, description="Current rent (₹ or paise int)")
    rent_after_possession: str          = Field("stops")
    rent_reduces_to: float              = Field(0.0, description="Reduced rent amount (₹ or paise int)")
    rent_overlap_months: int            = Field(2)

    # ── Income growth & profile ───────────────────────────────────────────────
    salary_growth_percent: float        = Field(0.0)
    income_stability: str               = Field("stable")
    user_age: int                       = Field(30)
    num_dependents: int                 = Field(0)

    # ── Bonus / ESOP ─────────────────────────────────────────────────────────
    bonus_events: List[BonusEvent]      = Field(default_factory=list)
    bonus_esop_expected_amount: float   = Field(0.0, description="Legacy: single bonus/ESOP amount (₹ or paise int)")
    bonus_esop_expected_month: int      = Field(0)

    # ── Planned future expenses ───────────────────────────────────────────────
    planned_expenses: List[PlannedExpense] = Field(default_factory=list)
    planned_major_expense_type: str     = Field("none")
    planned_major_expense_amount: float = Field(0.0, description="Legacy: planned expense (₹ or paise int)")
    planned_major_expense_month: int    = Field(0)

    # ── Tax ──────────────────────────────────────────────────────────────────
    tax_regime: str                     = Field("old")
    tax_slab_percent: float             = Field(30.0)
    section_80c_already_exhausted: bool = Field(False)

    # ── Rental income ─────────────────────────────────────────────────────────
    rental_income_expected: float       = Field(0.0, description="Expected monthly rent from new property (₹ or paise int)")
    rental_income_start_month: int      = Field(0)
    rental_occupancy_percent: float     = Field(85.0)

    # ── Income shock ─────────────────────────────────────────────────────────
    income_shock_custom_percent: float  = Field(0.0)
    income_shock_custom_months: int     = Field(0)

    # ── Living expense inflation ──────────────────────────────────────────────
    living_expense_inflation_percent: float = Field(6.0,
        description="Annual inflation rate on living expenses (%). Default 6%. "
                    "Applied monthly in the simulation so expenses grow realistically over time.")

    @field_validator("monthly_salary", "other_monthly_income", "spouse_income",
                     "existing_emis", "liquid_savings", "current_actual_monthly_expense",
                     "current_monthly_rent", "rent_reduces_to",
                     "bonus_esop_expected_amount", "planned_major_expense_amount",
                     "rental_income_expected",
                     mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Loan Details
# ─────────────────────────────────────────────────────────────────────────────

class LoanDetails(BaseModel):
    """
    Home loan parameters.
    Stress rate fields drive automatic multi-scenario runs in the stress engine.

    Bank-type tranche configuration:
      Different banks disburse loans in different numbers of tranches.
      Nationalised banks (SBI, PNB, BOB) typically use 6 tranches.
      Private banks (HDFC, ICICI, Axis) may use 4-5 tranches.
      HFCs (LIC HFL, Bajaj, PNB Housing) often use 5-7 tranches.
      The tranche_count and bank_type fields control this.
    """
    take_loan: bool             = True
    interest_rate: float        = Field(8.5, description="Base home loan interest rate %")
    tenure_years: int           = Field(15, description="Loan tenure in years (1–30)")
    loan_amount: Optional[float]= Field(None, description="Explicit loan amount override (₹)")
    tranche_mode: str           = Field("manual", description="milestone | manual")
    pre_emi_mode: bool          = Field(True)
    stress_rate_increase_1: float = Field(1.0)
    stress_rate_increase_2: float = Field(2.0)

    # Bank-type tranche configuration
    bank_type: str              = Field("nationalised",
        description="nationalised | private | hfc | custom. "
                    "Controls default tranche schedule when tranche_mode='milestone'. "
                    "nationalised=SBI/PNB/BOB (6 tranches), "
                    "private=HDFC/ICICI/Axis (4 tranches), "
                    "hfc=LIC HFL/Bajaj/PNB Housing (5 tranches), "
                    "custom=use tranche_count + custom_tranche_percentages.")
    tranche_count: Optional[int] = Field(None,
        description="Number of tranches (overrides bank_type default). Range: 3–10.")
    custom_tranche_percentages: Optional[list] = Field(None,
        description="Custom tranche percentages as a list (e.g. [20, 20, 20, 20, 20]). "
                    "Must sum to 100. Used only when bank_type='custom' or tranche_count is set.")

    @field_validator("loan_amount", mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else None


# ─────────────────────────────────────────────────────────────────────────────
# Payment Journey
# ─────────────────────────────────────────────────────────────────────────────

class PaymentStep(BaseModel):
    """
    A single payment tranche in the home buying journey.

    Monetary fields accept either rupees (float) or paise (int, divisible by 100, ≥10000).
    """
    step_type: str
    funding_source: str
    value_type: str
    percent: Optional[float]        = None
    amount: Optional[float]         = None
    timing_months: int              = 0
    self_funding_source: str        = Field("savings")
    mixed_self_amount: float        = 0.0
    mixed_loan_amount: float        = 0.0
    bank_will_fund: bool            = Field(True)
    schedule_type: str              = Field("time_linked")

    @field_validator("amount", "mixed_self_amount", "mixed_loan_amount", mode="before")
    @classmethod
    def _convert_paise(cls, v):
        return _to_inr(v) if v is not None else None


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
    Result of a single stress scenario run (rate shock, delay, income shock, or compound).
    verdict_would_be shows how verdict changes under stress.
    key_change is a human-readable one-liner for the UI.
    scenario_type distinguishes compound scenarios from individual ones for UI grouping.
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
    # "rate" | "delay" | "income" | "compound" — used by UI to group and style scenarios
    scenario_type: str              = Field("individual", description="rate | delay | income | compound")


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
