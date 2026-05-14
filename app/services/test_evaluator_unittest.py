import unittest

from app.models.schemas.evaluation import (
    EvaluationRequest,
    PropertyDetails,
    FinancialContext,
    LoanDetails,
    PaymentJourney,
    PaymentStep,
    TimelineDetails,
    ExistingEMI,
    BonusEvent,
)
from app.services import evaluator as ev
from app.services.engine import build_phase_journey, _emi
from app.services.stress_scenarios import (
    run_all_scenarios,
    run_compound_stress,
    run_rate_stress,
)
from app.services.persistence import create_save_payload, load_save_payload
from app.services.utils import fmt_inr, fmt_inr_full, paise_to_inr, inr_to_paise
from app.services.verdict import _adjusted_thresholds


def build_request(
    *,
    take_loan: bool = True,
    rent_mode: str = "stops",
    rent_reduces_to: float = 0.0,
    property_type: str = "under_construction",
    steps=None,
    monthly_salary: float = 150000,
    liquid_savings: float = 2500000,
    num_dependents: int = 0,
    income_stability: str = "stable",
    existing_emi_list=None,
    bonus_events=None,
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
            monthly_salary=monthly_salary,
            other_monthly_income=0,
            existing_emis=0,
            existing_emi_end_month=999,
            existing_emi_list=existing_emi_list or [],
            bonus_events=bonus_events or [],
            current_monthly_rent=25000,
            liquid_savings=liquid_savings,
            monthly_living_expenses_percent=35,
            rent_after_possession=rent_mode,
            rent_reduces_to=rent_reduces_to,
            rent_overlap_months=2,
            emergency_buffer_months="3-6 months",
            user_age=30,
            num_dependents=num_dependents,
            income_stability=income_stability,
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

    # ── Existing tests (1–4) ──────────────────────────────────────────────────

    def test_rejects_loan_steps_when_take_loan_false(self):
        """TC1: Validation rejects Loan-funded steps when take_loan=False."""
        steps = [
            PaymentStep(step_type="Token", funding_source="Loan", value_type="% of Property Price", percent=10, timing_months=0),
        ]
        req = build_request(take_loan=False, steps=steps)
        with self.assertRaises(ValueError):
            ev.evaluate(req)

    def test_requires_reduced_rent_amount_when_reduces_selected(self):
        """TC2: Validation rejects rent_after_possession='reduces' with rent_reduces_to=0."""
        req = build_request(rent_mode="reduces", rent_reduces_to=0.0)
        with self.assertRaises(ValueError):
            ev.evaluate(req)

    def test_happy_path_returns_expected_keys(self):
        """TC3: Happy path evaluation returns all required output fields."""
        req = build_request()
        res = ev.evaluate(req)
        self.assertIn(res.verdict.value, {"Good to Go", "Think Carefully", "Reconsider"})
        self.assertGreaterEqual(res.monthly_outflow_peak, 0)
        self.assertIn("foir", res.loan_summary)
        # 5-layer structure present
        self.assertIsNotNone(res.layer1)
        self.assertIsNotNone(res.layer2)
        self.assertIsNotNone(res.layer3)
        self.assertIsNotNone(res.layer4)
        self.assertIsNotNone(res.layer5)

    def test_ready_to_move_collapses_all_steps_to_month_0(self):
        """TC4: RTM property collapses all payment timings to month 0."""
        steps = [
            PaymentStep(step_type="Token", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=0),
            PaymentStep(step_type="Agreement Stage", funding_source="Self", value_type="% of Property Price", percent=10, timing_months=3),
        ]
        req = build_request(property_type="ready_to_move", steps=steps)
        journey, _, loan_disb = build_phase_journey(req)
        self.assertTrue(all(k == 0 for k in loan_disb.keys()))
        self.assertEqual(min(p["month"] for p in journey), 0)

    # ── New tests (5–10) ──────────────────────────────────────────────────────

    def test_emi_formula_correctness(self):
        """TC5: _emi() produces mathematically correct reducing-balance EMI.

        For principal=1,000,000, rate=8.5%, tenure=15yr:
          r = 8.5/12/100 = 0.007083...
          n = 180
          EMI = P * r * (1+r)^n / ((1+r)^n - 1) ≈ 9847
        """
        emi = _emi(1_000_000, 8.5, 15)
        # Known value: ~9847/month
        self.assertAlmostEqual(emi, 9847, delta=5)

        # Zero principal → zero EMI
        self.assertEqual(_emi(0, 8.5, 15), 0.0)

        # Verify total repayment > principal (interest must be positive)
        total_repaid = emi * 15 * 12
        self.assertGreater(total_repaid, 1_000_000)

        # Higher rate → higher EMI
        emi_high = _emi(1_000_000, 10.5, 15)
        self.assertGreater(emi_high, emi)

    def test_stress_scenarios_cover_all_types(self):
        """TC6: run_all_scenarios returns rate, delay, income, and compound types."""
        req = build_request()
        result = ev.evaluate(req)
        scenarios = run_all_scenarios(req, result.verdict)

        types = {s.scenario_type for s in scenarios}
        self.assertIn("rate",     types, "Missing rate stress scenario")
        self.assertIn("delay",    types, "Missing delay stress scenario")
        self.assertIn("income",   types, "Missing income shock scenario")
        self.assertIn("compound", types, "Missing compound stress scenario")

        # Exactly 2 compound scenarios (moderate + severe)
        compound = [s for s in scenarios if s.scenario_type == "compound"]
        self.assertEqual(len(compound), 2)

        # All scenarios have required fields
        for s in scenarios:
            self.assertIsNotNone(s.scenario_name)
            self.assertIsNotNone(s.verdict_would_be)
            self.assertIsInstance(s.verdict_changes, bool)
            self.assertIsNotNone(s.key_change)

    def test_compound_scenario_applies_both_mutations(self):
        """TC7: Compound scenario applies rate bump AND income reduction simultaneously.

        The compound scenario must produce a worse outcome than either
        individual stressor alone — verifying both mutations are applied.
        """
        req = build_request()
        base_result = ev.evaluate(req)
        base_verdict = base_result.verdict

        # Individual stressors
        rate_only   = run_rate_stress(req, base_verdict, 2.0)

        # Compound: same rate bump + income shock
        compound = run_compound_stress(
            req, base_verdict,
            shock_percent=30,
            shock_duration_months=6,
            rate_bump=2.0,
            scenario_label="Test compound",
        )

        # Compound worst_stress_ratio must be >= rate-only (both stressors applied)
        self.assertGreaterEqual(
            compound.worst_stress_ratio,
            rate_only.worst_stress_ratio,
            "Compound scenario should be at least as stressed as rate-only",
        )

        # Compound worst_surplus must be <= rate-only (more cash pressure)
        self.assertLessEqual(
            compound.worst_surplus,
            rate_only.worst_surplus,
            "Compound scenario should leave less surplus than rate-only",
        )

        # scenario_params must carry both stressor fields
        self.assertIn("rate_bump_percent",    compound.scenario_params)
        self.assertIn("shock_percent",        compound.scenario_params)
        self.assertIn("combined_monthly_hit", compound.scenario_params)
        self.assertEqual(compound.scenario_params["rate_bump_percent"], 2.0)
        self.assertEqual(compound.scenario_params["shock_percent"],     30)

    def test_personalised_thresholds_tighten_for_dependents_and_unstable_income(self):
        """TC8: Personalised thresholds are stricter for high-risk profiles.

        Base thresholds: think=0.90, reconsider=1.10
        With 2 dependents + uncertain income: both should be lower.
        """
        # Base profile
        fc_base = build_request().financial_context
        think_base, reconsider_base = _adjusted_thresholds(fc_base, "self_use")
        self.assertAlmostEqual(think_base,      0.90, places=2)
        self.assertAlmostEqual(reconsider_base, 1.10, places=2)

        # High-risk profile: 2 dependents + uncertain income
        fc_risky = build_request(
            num_dependents=2,
            income_stability="uncertain",
        ).financial_context
        think_risky, reconsider_risky = _adjusted_thresholds(fc_risky, "self_use")

        self.assertLess(think_risky,      think_base,      "Risky profile should have lower think threshold")
        self.assertLess(reconsider_risky, reconsider_base, "Risky profile should have lower reconsider threshold")

        # Investment purpose also tightens thresholds
        think_invest, reconsider_invest = _adjusted_thresholds(fc_base, "investment")
        self.assertLess(think_invest,      think_base)
        self.assertLess(reconsider_invest, reconsider_base)

        # Floors: thresholds never go below 0.70 / 0.85
        fc_extreme = build_request(num_dependents=5, income_stability="uncertain").financial_context
        think_floor, reconsider_floor = _adjusted_thresholds(fc_extreme, "investment")
        self.assertGreaterEqual(think_floor,      0.70)
        self.assertGreaterEqual(reconsider_floor, 0.85)

    def test_save_resume_round_trip(self):
        """TC9: Save payload encrypts and decrypts back to the original request dict.

        Verifies:
          - create_save_payload returns analysis_id, encrypted_token, expires_at
          - load_save_payload decrypts back to the original request dict
          - Key financial fields survive the round-trip unchanged
        """
        req = build_request()
        req_dict = req.model_dump()

        saved = create_save_payload(req_dict)

        # Required keys present
        self.assertIn("analysis_id",     saved)
        self.assertIn("encrypted_token", saved)
        self.assertIn("expires_at",      saved)

        # Token is a non-empty string
        self.assertIsInstance(saved["encrypted_token"], str)
        self.assertGreater(len(saved["encrypted_token"]), 20)

        # Round-trip: decrypt and verify key fields
        restored = load_save_payload(saved["encrypted_token"])
        self.assertIsNotNone(restored, "load_save_payload returned None — decryption failed")

        # Core financial values survive round-trip
        self.assertEqual(
            restored["property_details"]["base_price"],
            req_dict["property_details"]["base_price"],
        )
        self.assertEqual(
            restored["financial_context"]["monthly_salary"],
            req_dict["financial_context"]["monthly_salary"],
        )
        self.assertEqual(
            restored["loan_details"]["interest_rate"],
            req_dict["loan_details"]["interest_rate"],
        )

        # Tampered token returns None
        bad_token = saved["encrypted_token"][:-5] + "XXXXX"
        self.assertIsNone(load_save_payload(bad_token))

    def test_indian_number_formatting(self):
        """TC10: fmt_inr produces correct lakh/crore short notation.

        Verifies the Indian number formatting utility used throughout the UI
        and Python services produces correct output for key amounts.
        """
        # Crore range
        self.assertEqual(fmt_inr(13_000_000),  "₹1.3 Cr")
        self.assertEqual(fmt_inr(10_000_000),  "₹1 Cr")
        self.assertEqual(fmt_inr(25_000_000),  "₹2.5 Cr")

        # Lakh range
        self.assertEqual(fmt_inr(1_300_000),   "₹13 L")
        self.assertEqual(fmt_inr(500_000),      "₹5 L")
        self.assertEqual(fmt_inr(150_000),      "₹1.5 L")

        # Below 1 lakh — Indian comma notation
        self.assertEqual(fmt_inr(45_000),       "₹45,000")
        self.assertEqual(fmt_inr(1_000),        "₹1,000")

        # Zero
        self.assertEqual(fmt_inr(0),            "₹0")

        # Negative
        self.assertEqual(fmt_inr(-500_000),     "−₹5 L")

        # Full notation
        self.assertEqual(fmt_inr_full(13_000_000), "₹1,30,00,000")
        self.assertEqual(fmt_inr_full(45_000),      "₹45,000")

        # full=True appends Indian comma in parens for large amounts
        result = fmt_inr(13_000_000, full=True)
        self.assertIn("₹1.3 Cr",       result)
        self.assertIn("₹1,30,00,000",  result)

        # Paise conversion utilities (used by persistence/utils)
        self.assertEqual(paise_to_inr(130_000_000), 1_300_000.0)
        self.assertEqual(inr_to_paise(1_300_000.0), 130_000_000)


if __name__ == "__main__":
    unittest.main()

