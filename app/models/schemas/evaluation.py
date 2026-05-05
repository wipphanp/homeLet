from pydantic import BaseModel, Field
from typing import List, Optional, Dict
from enum import Enum

class VerdictEnum(str, Enum):
    BUY = "BUY"
    CAUTION = "CAUTION"
    DO_NOT_BUY = "DO NOT BUY"

class PropertyDetails(BaseModel):
    base_price: float = Field(..., description="Base price of the property")
    gst_property_rate: float = Field(5.0, description="GST rate on property price (%)")
    other_charges: float = Field(0.0, description="Other charges (maintenance, parking, etc.)")
    gst_other_charges_rate: float = Field(18.0, description="GST rate on other charges (%)")
    stamp_duty_rate: float = Field(6.0, description="Stamp duty rate (%)")
    registration_fee: float = Field(40000, description="Registration fee")

class FinancialContext(BaseModel):
    monthly_salary: float
    other_monthly_income: float = 0.0
    existing_emis: float = 0.0
    current_monthly_rent: float = 0.0
    liquid_savings: float
    monthly_living_expenses_percent: float = 35.0
    rent_after_possession: str = "stops"  # "stops", "same", "reduces"
    rent_reduces_to: float = 0.0
    emergency_buffer_months: str = "3-6 months"
    user_age: int = 30 # Default age for retirement alignment

class LoanDetails(BaseModel):
    take_loan: bool = True
    interest_rate: float = 8.5
    tenure_years: int = 15
    loan_amount: Optional[float] = None 

class PaymentStep(BaseModel):
    step_type: str 
    funding_source: str 
    value_type: str 
    percent: Optional[float] = None
    amount: Optional[float] = None
    timing_months: int = 0

class PaymentJourney(BaseModel):
    steps: List[PaymentStep]

class TimelineDetails(BaseModel):
    possession_month: int
    possession_year: int

class EvaluationRequest(BaseModel):
    property_details: PropertyDetails
    financial_context: FinancialContext
    loan_details: LoanDetails
    payment_journey: PaymentJourney
    timeline_details: TimelineDetails

class EvaluationResult(BaseModel):
    total_cost: float
    cost_breakdown: Dict[str, float]
    verdict: VerdictEnum
    score: float
    reasoning: List[str]
    risks: List[str]
    recommendations: List[str]
    monthly_outflow_peak: float
    savings_after_purchase: float
    loan_summary: Dict[str, float]
    timeline_preview: List[Dict[str, str]]
    stress_test: Dict[str, float] # Results for +2% interest scenario
    tax_benefits: Dict[str, float] # Estimated Section 24b/80C monthly savings
    cash_flow_series: List[Dict[str, float]] # Monthly cash flow for Chart.js
