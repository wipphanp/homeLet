from typing import List, Dict, Optional
from app.models.schemas.evaluation import (
    PropertyDetails, FinancialContext, EvaluationResult, VerdictEnum, 
    EvaluationRequest, LoanDetails, PaymentJourney, PaymentStep, TimelineDetails
)

class HomeBuyingEvaluator:
    @staticmethod
    def _buffer_months(selection: str) -> int:
        if selection == "Less than 3 months":
            return 2
        if selection == "6-12 months":
            return 6
        if selection == "More than 12 months":
            return 12
        return 4

    @staticmethod
    def _rent_after_possession(fc: FinancialContext) -> float:
        current = float(fc.current_monthly_rent or 0.0)
        if fc.rent_after_possession == "stops":
            return 0.0
        if fc.rent_after_possession == "reduces":
            reduces_to = float(getattr(fc, "rent_reduces_to", 0.0) or 0.0)
            return max(0.0, min(current, reduces_to))
        return current

    @staticmethod
    def _validate_request(request: EvaluationRequest) -> None:
        pd = request.property_details
        fc = request.financial_context
        ld = request.loan_details
        pj = request.payment_journey

        total_monthly_income = fc.monthly_salary + fc.other_monthly_income
        if total_monthly_income <= 0:
            raise ValueError("Total monthly income must be greater than 0.")
        if fc.liquid_savings < 0:
            raise ValueError("Liquid savings cannot be negative.")
        if fc.monthly_living_expenses_percent < 0 or fc.monthly_living_expenses_percent > 100:
            raise ValueError("Monthly living expenses percent must be between 0 and 100.")

        if pd.base_price <= 0:
            raise ValueError("Base property price must be greater than 0.")
        if pd.other_charges < 0:
            raise ValueError("Other charges cannot be negative.")

        if not pj.steps:
            raise ValueError("Payment journey must contain at least one payment step.")

        allowed_step_types = {
            "Token",
            "Agreement Stage",
            "Construction Tranche",
            "Stamp Duty + Registration",
            "Other Charges",
        }
        allowed_sources = {"Self", "Loan"}
        allowed_value_types = {"% of Property Price", "Fixed Amount"}

        percent_total = 0.0
        for idx, step in enumerate(pj.steps, start=1):
            if not step.step_type or step.step_type not in allowed_step_types:
                raise ValueError(f"Payment step {idx}: invalid step type.")
            if not step.funding_source or step.funding_source not in allowed_sources:
                raise ValueError(f"Payment step {idx}: invalid funding source.")
            if not step.value_type or step.value_type not in allowed_value_types:
                raise ValueError(f"Payment step {idx}: invalid value type.")
            if step.timing_months is None or step.timing_months < 0:
                raise ValueError(f"Payment step {idx}: timing must be 0 or higher.")

            if step.value_type == "% of Property Price":
                if step.percent is None:
                    raise ValueError(f"Payment step {idx}: percent is required.")
                if step.percent < 0 or step.percent > 100:
                    raise ValueError(f"Payment step {idx}: percent must be between 0 and 100.")
                percent_total += step.percent
            else:
                if step.amount is None:
                    raise ValueError(f"Payment step {idx}: amount is required.")
                if step.amount < 0:
                    raise ValueError(f"Payment step {idx}: amount cannot be negative.")

        if percent_total > 100.0001:
            raise ValueError("Payment journey percent coverage exceeds 100% of base property price.")

        if not ld.take_loan and any(s.funding_source == "Loan" for s in pj.steps):
            raise ValueError("Loan is set to 'No', but payment journey includes steps funded by 'Loan'.")

        if fc.rent_after_possession == "reduces":
            current = float(fc.current_monthly_rent or 0.0)
            reduces_to = float(getattr(fc, "rent_reduces_to", 0.0) or 0.0)
            if reduces_to <= 0:
                raise ValueError("Rent after possession is set to 'reduces', but reduced rent amount is missing.")
            if reduces_to > current:
                raise ValueError("Reduced rent amount cannot exceed current monthly rent.")

    @staticmethod
    def calculate_total_cost(property_details: PropertyDetails) -> Dict[str, float]:
        gst_property = property_details.base_price * (property_details.gst_property_rate / 100)
        gst_other = property_details.other_charges * (property_details.gst_other_charges_rate / 100)
        stamp_duty = property_details.base_price * (property_details.stamp_duty_rate / 100)
        
        total_cash = (
            property_details.base_price +
            gst_property +
            property_details.other_charges +
            gst_other +
            stamp_duty +
            property_details.registration_fee
        )
        
        return {
            "property_price": property_details.base_price,
            "gst_on_property": gst_property,
            "other_charges": property_details.other_charges,
            "gst_on_other_charges": gst_other,
            "stamp_duty": stamp_duty,
            "registration": property_details.registration_fee,
            "total_cash_you_will_pay": total_cash
        }

    @staticmethod
    def calculate_emi(principal: float, annual_rate: float, years: int) -> float:
        if principal <= 0: return 0
        r = annual_rate / 12 / 100
        n = years * 12
        emi = principal * r * ((1 + r)**n) / (((1 + r)**n) - 1)
        return emi

    @staticmethod
    def evaluate(request: EvaluationRequest) -> EvaluationResult:
        HomeBuyingEvaluator._validate_request(request)

        pd = request.property_details
        fc = request.financial_context
        ld = request.loan_details
        pj = request.payment_journey
        td = request.timeline_details

        cost_breakdown = HomeBuyingEvaluator.calculate_total_cost(pd)
        total_cost = cost_breakdown["total_cash_you_will_pay"]

        total_monthly_income = fc.monthly_salary + fc.other_monthly_income
        living_expenses = total_monthly_income * (fc.monthly_living_expenses_percent / 100)

        total_loan_amount = 0.0
        total_self_funded = 0.0
        timeline_preview: List[Dict[str, str]] = []
        cash_flow_series: List[Dict[str, float]] = []

        loan_disbursement_by_month: Dict[int, float] = {}
        sorted_steps = sorted(pj.steps, key=lambda x: x.timing_months)
        current_savings = float(fc.liquid_savings)

        for step in sorted_steps:
            step_base = 0.0
            if step.value_type == "% of Property Price":
                step_base = pd.base_price * (float(step.percent) / 100.0)
            else:
                step_base = float(step.amount)

            step_gst = 0.0
            if step.step_type in ["Token", "Agreement Stage", "Construction Tranche"]:
                step_gst = step_base * (pd.gst_property_rate / 100.0)
            elif step.step_type == "Other Charges":
                step_gst = step_base * (pd.gst_other_charges_rate / 100.0)
            elif step.step_type == "Stamp Duty + Registration":
                step_base = (pd.base_price * (pd.stamp_duty_rate / 100.0)) + pd.registration_fee
                step_gst = 0.0

            step_total = step_base + step_gst
            month_key = int(step.timing_months)

            if step.funding_source == "Loan":
                total_loan_amount += step_total
                loan_disbursement_by_month[month_key] = loan_disbursement_by_month.get(month_key, 0.0) + step_total
            else:
                total_self_funded += step_total
                current_savings -= step_total

            timeline_preview.append({
                "label": f"{step.step_type} (+{month_key}m)",
                "amount": f"₹{step_total:,.0f}",
                "source": step.funding_source
            })

            cash_flow_series.append({
                "month": month_key,
                "savings": max(0.0, current_savings),
                "outflow": step_total if step.funding_source == "Self" else 0.0
            })

        if not cash_flow_series:
            cash_flow_series.append({"month": 0, "savings": max(0.0, current_savings), "outflow": 0.0})

        construction_months = max(int(s.timing_months) for s in pj.steps) if pj.steps else 0

        pre_emi_peak = 0.0
        pre_emi_total = 0.0
        if ld.take_loan and total_loan_amount > 0 and construction_months > 0:
            monthly_rate = ld.interest_rate / 12.0 / 100.0
            disbursed = 0.0
            for m in range(0, construction_months + 1):
                disbursed += loan_disbursement_by_month.get(m, 0.0)
                pre_emi = disbursed * monthly_rate
                pre_emi_total += pre_emi
                if pre_emi > pre_emi_peak:
                    pre_emi_peak = pre_emi

        if ld.take_loan:
            emi = HomeBuyingEvaluator.calculate_emi(total_loan_amount, ld.interest_rate, ld.tenure_years)
            stress_interest = ld.interest_rate + 2.0
            stress_emi = HomeBuyingEvaluator.calculate_emi(total_loan_amount, stress_interest, ld.tenure_years)
        else:
            emi = 0.0
            stress_emi = 0.0
            stress_interest = 0.0

        total_interest = (emi * ld.tenure_years * 12.0) - total_loan_amount if ld.take_loan else 0.0

        if ld.take_loan and total_loan_amount > 0:
            annual_interest_first_year = total_loan_amount * (ld.interest_rate / 100.0)
            interest_deduction = min(200000.0, annual_interest_first_year)
            principal_component_year = max(0.0, (emi * 12.0) - annual_interest_first_year)
            principal_deduction = min(150000.0, principal_component_year)
            monthly_tax_saving = (interest_deduction + principal_deduction) * 0.3 / 12.0
        else:
            interest_deduction = 0.0
            principal_deduction = 0.0
            monthly_tax_saving = 0.0

        rent_before = float(fc.current_monthly_rent or 0.0)
        rent_after = HomeBuyingEvaluator._rent_after_possession(fc)

        foir = (emi + fc.existing_emis) / total_monthly_income if total_monthly_income > 0 else 0.0
        stress_foir = ((stress_emi + fc.existing_emis) / total_monthly_income) if total_monthly_income > 0 else 0.0

        monthly_surplus_pre = total_monthly_income - living_expenses - fc.existing_emis - rent_before - pre_emi_peak
        monthly_surplus_post = total_monthly_income - living_expenses - fc.existing_emis - rent_after - emi + monthly_tax_saving

        burn_pre = living_expenses + fc.existing_emis + rent_before + pre_emi_peak
        burn_post = living_expenses + fc.existing_emis + rent_after + emi

        required_buffer_months = HomeBuyingEvaluator._buffer_months(fc.emergency_buffer_months)
        remaining_savings = current_savings
        remaining_buffer_months = (remaining_savings / burn_post) if burn_post > 0 else 999.0

        monthly_outflow_peak = max(
            fc.existing_emis + rent_before + pre_emi_peak,
            fc.existing_emis + rent_after + emi
        )

        reasoning: List[str] = []
        risks: List[str] = []
        recommendations: List[str] = []
        score = 100.0

        if ld.take_loan and total_loan_amount > 0:
            years_to_retirement = 60 - fc.user_age
            if ld.tenure_years > years_to_retirement:
                score -= 15
                risks.append(f"Loan tenure ({ld.tenure_years} years) exceeds the retirement alignment check (age 60).")
                recommendations.append("Reduce loan tenure or plan for early closure before retirement.")

            if stress_foir > 0.60:
                score -= 10
                risks.append("High interest-rate sensitivity. A +2% hike pushes debt ratio into unsafe levels.")

        if foir > 0.50:
            score -= 35
            risks.append(f"High FOIR ({foir:.0%}). EMI burden is above safe limits.")
            recommendations.append("Consider a lower-priced property or increase your down payment.")
        elif foir > 0.40:
            score -= 10
            reasoning.append(f"Moderate FOIR ({foir:.0%}). Financial flexibility will be reduced.")
        else:
            reasoning.append(f"FOIR looks manageable at {foir:.0%}.")

        if monthly_surplus_post < 0:
            score -= 25
            risks.append("Monthly cash flow turns negative after possession (income - expenses - EMIs - rent).")
            recommendations.append("Increase down payment, reduce loan, or reassess property price to restore monthly surplus.")
        elif monthly_surplus_post < (0.10 * total_monthly_income):
            score -= 10
            reasoning.append("Post-possession monthly surplus is tight; small shocks could cause stress.")

        if monthly_surplus_pre < 0:
            score -= 10
            risks.append("During construction, pre-EMI + rent + existing EMIs may exceed monthly affordability.")
            recommendations.append("Plan for construction-phase cashflow (rent + pre-EMI) or adjust funding schedule.")

        if fc.liquid_savings < total_self_funded:
            score -= 40
            risks.append(f"Upfront self-funded requirement (₹{total_self_funded:,.0f}) exceeds current liquid savings.")
            recommendations.append("Secure additional funds or negotiate a payment schedule with lower early outflows.")

        if remaining_buffer_months < required_buffer_months:
            score -= 20
            risks.append(f"Emergency buffer after payments is ~{remaining_buffer_months:.1f} months (target: {required_buffer_months} months).")
            recommendations.append("Maintain your chosen survival buffer before committing to the purchase.")
        else:
            reasoning.append(f"Emergency buffer after payments is ~{remaining_buffer_months:.1f} months (target: {required_buffer_months} months).")

        if monthly_tax_saving > 0:
            reasoning.append(f"Estimated tax benefit (Year 1) adds ~₹{monthly_tax_saving:,.0f}/month to net affordability.")

        if ld.take_loan and pre_emi_peak > 0:
            reasoning.append(f"Estimated construction-phase pre-EMI peak is ~₹{pre_emi_peak:,.0f}/month.")

        score = max(0.0, min(100.0, score))

        if score >= 80:
            verdict = VerdictEnum.BUY
            reasoning.append("Overall affordability and buffers look healthy for this purchase.")
        elif score >= 50:
            verdict = VerdictEnum.CAUTION
            reasoning.append("Proceed only with clear risk mitigations and tighter cashflow planning.")
        else:
            verdict = VerdictEnum.DO_NOT_BUY
            reasoning.append("This purchase creates severe financial stress in its current structure.")

        return EvaluationResult(
            total_cost=total_cost,
            cost_breakdown=cost_breakdown,
            verdict=verdict,
            score=score,
            reasoning=reasoning,
            risks=risks,
            recommendations=recommendations,
            monthly_outflow_peak=monthly_outflow_peak,
            savings_after_purchase=max(0.0, remaining_savings),
            loan_summary={
                "principal": total_loan_amount,
                "emi": emi,
                "total_interest": total_interest,
                "foir": foir * 100,
                "tax_savings_monthly": monthly_tax_saving,
                "pre_emi_peak": pre_emi_peak,
                "pre_emi_total": pre_emi_total,
                "monthly_surplus_pre_possession": monthly_surplus_pre,
                "monthly_surplus_post_possession": monthly_surplus_post,
                "rent_before_possession": rent_before,
                "rent_after_possession": rent_after,
                "emergency_buffer_required_months": float(required_buffer_months),
                "emergency_buffer_remaining_months": remaining_buffer_months,
                "construction_months": float(construction_months),
            },
            timeline_preview=timeline_preview,
            stress_test={
                "stress_emi": stress_emi,
                "emi_increase": stress_emi - emi,
                "stress_foir": stress_foir * 100
            },
            tax_benefits={
                "section_24b": interest_deduction,
                "section_80c": principal_deduction,
                "monthly_benefit": monthly_tax_saving
            },
            cash_flow_series=cash_flow_series
        )
