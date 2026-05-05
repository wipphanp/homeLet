import unittest

from app.models.schemas.evaluation import (
    EvaluationRequest,
    PropertyDetails,
    FinancialContext,
    LoanDetails,
    PaymentJourney,
    PaymentStep,
    TimelineDetails,
)
from app.services.evaluator import HomeBuyingEvaluator


def build_request(*, take_loan: bool = True, rent_mode: str = "stops", rent_reduces_to: float = 0.0, steps=None):
    if steps is None:
        steps = [
            PaymentStep(step_type="Token", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=0),
            PaymentStep(step_type="Agreement Stage", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=3),
            PaymentStep(step_type="Construction Tranche", funding_source="Loan", value_type="% of Property Price", percent=70, timing_months=18),
            PaymentStep(step_type="Stamp Duty + Registration", funding_source="Self", value_type="Fixed Amount", amount=0, timing_months=3),
            PaymentStep(step_type="Other Charges", funding_source="Self", value_type="Fixed Amount", amount=200000, timing_months=2),
        ]

    return EvaluationRequest(
        property_details=PropertyDetails(
            base_price=13000000,
            other_charges=200000,
            stamp_duty_rate=6,
            registration_fee=40000,
        ),
        financial_context=FinancialContext(
            monthly_salary=150000,
            other_monthly_income=0,
            existing_emis=0,
            current_monthly_rent=25000,
            liquid_savings=2500000,
            monthly_living_expenses_percent=35,
            rent_after_possession=rent_mode,
            rent_reduces_to=rent_reduces_to,
            emergency_buffer_months="3-6 months",
            user_age=30,
        ),
        loan_details=LoanDetails(take_loan=take_loan, interest_rate=8.5, tenure_years=15),
        payment_journey=PaymentJourney(steps=steps),
        timeline_details=TimelineDetails(possession_month=5, possession_year=2027),
    )


class EvaluatorTests(unittest.TestCase):
    def test_rejects_loan_steps_when_take_loan_false(self):
        req = build_request(take_loan=False)
        with self.assertRaises(ValueError):
            HomeBuyingEvaluator.evaluate(req)

    def test_requires_reduced_rent_amount_when_reduces_selected(self):
        req = build_request(rent_mode="reduces", rent_reduces_to=0.0)
        with self.assertRaises(ValueError):
            HomeBuyingEvaluator.evaluate(req)

    def test_rejects_percent_over_100(self):
        steps = [
            PaymentStep(step_type="Token", funding_source="Self", value_type="% of Property Price", percent=60, timing_months=0),
            PaymentStep(step_type="Agreement Stage", funding_source="Self", value_type="% of Property Price", percent=60, timing_months=1),
        ]
        req = build_request(steps=steps)
        with self.assertRaises(ValueError):
            HomeBuyingEvaluator.evaluate(req)

    def test_happy_path_returns_expected_keys(self):
        req = build_request()
        res = HomeBuyingEvaluator.evaluate(req)
        self.assertIn(res.verdict.value, {"BUY", "CAUTION", "DO NOT BUY"})
        self.assertGreaterEqual(res.monthly_outflow_peak, 0)
        self.assertIn("foir", res.loan_summary)
        self.assertIn("pre_emi_peak", res.loan_summary)
        self.assertIn("emergency_buffer_remaining_months", res.loan_summary)

    def test_pre_emi_peak_is_positive_when_loan_disbursed_before_possession(self):
        steps = [
            PaymentStep(step_type="Token", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=0),
            PaymentStep(step_type="Construction Tranche", funding_source="Loan", value_type="% of Property Price", percent=10, timing_months=1),
            PaymentStep(step_type="Construction Tranche", funding_source="Loan", value_type="% of Property Price", percent=10, timing_months=2),
        ]
        req = build_request(steps=steps)
        res = HomeBuyingEvaluator.evaluate(req)
        self.assertGreater(res.loan_summary.get("pre_emi_peak", 0), 0)


if __name__ == "__main__":
    unittest.main()

