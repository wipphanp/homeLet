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
from app.services import evaluator as ev
from app.services.engine import build_phase_journey


def build_request(
    *,
    take_loan: bool = True,
    rent_mode: str = "stops",
    rent_reduces_to: float = 0.0,
    property_type: str = "under_construction",
    steps=None,
):
    if steps is None:
        steps = [
            PaymentStep(step_type="Token", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=0),
            PaymentStep(step_type="Agreement Stage", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=3),
            PaymentStep(step_type="Stamp Duty + Registration", funding_source="Self", value_type="Fixed Amount", amount=0, timing_months=3),
            PaymentStep(step_type="Other Charges", funding_source="Self", value_type="Fixed Amount", amount=200000, timing_months=2),
        ]

    return EvaluationRequest(
        property_details=PropertyDetails(
            base_price=13000000,
            property_type=property_type,
            other_charges=200000,
            stamp_duty_rate=6,
            registration_fee=40000,
        ),
        financial_context=FinancialContext(
            monthly_salary=150000,
            other_monthly_income=0,
            existing_emis=0,
            existing_emi_end_month=999,
            current_monthly_rent=25000,
            liquid_savings=2500000,
            monthly_living_expenses_percent=35,
            rent_after_possession=rent_mode,
            rent_reduces_to=rent_reduces_to,
            rent_overlap_months=2,
            emergency_buffer_months="3-6 months",
            user_age=30,
        ),
        loan_details=LoanDetails(
            take_loan=take_loan,
            loan_amount=10400000 if take_loan else None,
            tranche_mode="milestone",
            interest_rate=8.5,
            tenure_years=15,
        ),
        payment_journey=PaymentJourney(steps=steps),
        timeline_details=TimelineDetails(possession_month=5, possession_year=2027, possession_in_months=24),
    )


class EvaluatorTests(unittest.TestCase):
    def test_rejects_loan_steps_when_take_loan_false(self):
        steps = [
            PaymentStep(step_type="Token", funding_source="Loan", value_type="% of Property Price", percent=10, timing_months=0),
        ]
        req = build_request(take_loan=False, steps=steps)
        with self.assertRaises(ValueError):
            ev.evaluate(req)

    def test_requires_reduced_rent_amount_when_reduces_selected(self):
        req = build_request(rent_mode="reduces", rent_reduces_to=0.0)
        with self.assertRaises(ValueError):
            ev.evaluate(req)

    def test_happy_path_returns_expected_keys(self):
        req = build_request()
        res = ev.evaluate(req)
        self.assertIn(res.verdict.value, {"Good to Go", "Think Carefully", "Reconsider"})
        self.assertGreaterEqual(res.monthly_outflow_peak, 0)
        self.assertIn("foir", res.loan_summary)

    def test_ready_to_move_collapses_all_steps_to_month_0(self):
        steps = [
            PaymentStep(step_type="Token", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=0),
            PaymentStep(step_type="Agreement Stage", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=3),
        ]
        req = build_request(property_type="ready_to_move", steps=steps)
        journey, _, loan_disb = build_phase_journey(req)
        self.assertTrue(all(k == 0 for k in loan_disb.keys()))
        self.assertEqual(min(p["month"] for p in journey), 0)


if __name__ == "__main__":
    unittest.main()

