from typing import List, Dict, Optional
from app.models.schemas.evaluation import (
    PropertyDetails, FinancialContext, EvaluationResult, VerdictEnum, 
    EvaluationRequest, LoanDetails, PaymentJourney, PaymentStep, TimelineDetails
)

class HomeBuyingEvaluator:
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
        pd = request.property_details
        fc = request.financial_context
        ld = request.loan_details
        pj = request.payment_journey
        td = request.timeline_details

        cost_breakdown = HomeBuyingEvaluator.calculate_total_cost(pd)
        total_cost = cost_breakdown["total_cash_you_will_pay"]
        
        # 1. Analyze Payment Journey & Cash Flow Series
        total_loan_amount = 0
        total_self_funded = 0
        timeline_preview = []
        cash_flow_series = [] # For Chart.js
        
        # Sort steps by timing for series
        sorted_steps = sorted(pj.steps, key=lambda x: x.timing_months)
        current_savings = fc.liquid_savings
        
        for step in sorted_steps:
            step_base = 0
            if step.value_type == "% of Property Price":
                step_base = pd.base_price * (step.percent / 100)
            else:
                step_base = step.amount
            
            step_gst = 0
            if step.step_type in ["Token", "Agreement Stage", "Construction Tranche"]:
                step_gst = step_base * (pd.gst_property_rate / 100)
            elif step.step_type == "Other Charges":
                step_gst = step_base * (pd.gst_other_charges_rate / 100)
            elif step.step_type == "Stamp Duty + Registration":
                step_base = (pd.base_price * (pd.stamp_duty_rate / 100)) + pd.registration_fee
                step_gst = 0
            
            step_total = step_base + step_gst
            
            if step.funding_source == "Loan":
                total_loan_amount += step_total
            else:
                total_self_funded += step_total
                current_savings -= step_total
            
            timeline_preview.append({
                "label": f"{step.step_type} (+{step.timing_months}m)",
                "amount": f"₹{step_total:,.0f}",
                "source": step.funding_source
            })
            
            cash_flow_series.append({
                "month": step.timing_months,
                "savings": max(0, current_savings),
                "outflow": step_total if step.funding_source == "Self" else 0
            })

        # 2. Loan & Stress Test Calculations
        emi = HomeBuyingEvaluator.calculate_emi(total_loan_amount, ld.interest_rate, ld.tenure_years)
        stress_interest = ld.interest_rate + 2.0
        stress_emi = HomeBuyingEvaluator.calculate_emi(total_loan_amount, stress_interest, ld.tenure_years)
        
        total_interest = (emi * ld.tenure_years * 12) - total_loan_amount
        
        # 3. Tax Benefits (Section 24b up to 2L interest, 80C up to 1.5L principal)
        annual_interest_first_year = total_loan_amount * (ld.interest_rate / 100)
        interest_deduction = min(200000, annual_interest_first_year)
        principal_deduction = min(150000, emi * 12 - annual_interest_first_year)
        # Assuming 30% tax bracket for premium buyers
        monthly_tax_saving = (interest_deduction + principal_deduction) * 0.3 / 12

        # 4. Financial Analysis
        total_monthly_income = fc.monthly_salary + fc.other_monthly_income
        living_expenses = total_monthly_income * (fc.monthly_living_expenses_percent / 100)
        available_surplus = total_monthly_income - living_expenses - fc.existing_emis
        
        remaining_savings = current_savings
        foir = (emi + fc.existing_emis) / total_monthly_income
        
        reasoning = []
        risks = []
        recommendations = []
        score = 100.0
        
        # 5. Advanced Risk Assessment
        
        # Risk: Retirement Alignment (Indian Context: Retirement at 60)
        years_to_retirement = 60 - fc.user_age
        if ld.tenure_years > years_to_retirement:
            score -= 15
            risks.append(f"Loan tenure ({ld.tenure_years} years) exceeds your retirement age (60).")
            recommendations.append("Consider reducing the loan tenure or planning for early closure.")

        # Risk: Interest Rate Sensitivity (Stress Test)
        stress_foir = (stress_emi + fc.existing_emis) / total_monthly_income
        if stress_foir > 0.60:
            score -= 10
            risks.append("Extreme sensitivity to interest rates. A 2% hike would push your debt ratio to unsafe levels.")
        
        # Standard Risks
        if foir > 0.50:
            score -= 35
            risks.append(f"High debt-to-income ratio ({foir:.0%}). EMI exceeds safe limits.")
            recommendations.append("Consider a lower-priced property or increase your down payment.")
        elif foir > 0.40:
            score -= 10
            reasoning.append(f"Moderate debt-to-income ratio ({foir:.0%}). Financial flexibility will be reduced.")

        if fc.liquid_savings < total_self_funded:
            score -= 40
            risks.append(f"Upfront cash requirement (₹{total_self_funded:,.0f}) exceeds current liquid savings.")
            recommendations.append("Secure additional funds or negotiate a lower down payment schedule.")
        elif remaining_savings < (living_expenses * 3):
            score -= 20
            risks.append("Critically low emergency buffer after purchase.")
            recommendations.append("Build a 6-12 month survival buffer before locking in.")

        # Net Benefit Integration
        if monthly_tax_saving > 5000:
            reasoning.append(f"Estimated monthly tax benefit of ₹{monthly_tax_saving:,.0f} improves real affordability.")

        # Verdict
        if score >= 80:
            verdict = VerdictEnum.BUY
            reasoning.append("Strong overall financial alignment and manageable risk profile.")
        elif score >= 50:
            verdict = VerdictEnum.CAUTION
            reasoning.append("Financial stress points identified. Proceed with risk mitigation.")
        else:
            verdict = VerdictEnum.DO_NOT_BUY
            reasoning.append("Severe financial risks. The purchase significantly compromises your financial stability.")

        return EvaluationResult(
            total_cost=total_cost,
            cost_breakdown=cost_breakdown,
            verdict=verdict,
            score=score,
            reasoning=reasoning,
            risks=risks,
            recommendations=recommendations,
            monthly_outflow_peak=emi + fc.existing_emis,
            savings_after_purchase=max(0, remaining_savings),
            loan_summary={
                "principal": total_loan_amount,
                "emi": emi,
                "total_interest": total_interest,
                "foir": foir * 100,
                "tax_savings_monthly": monthly_tax_saving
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
