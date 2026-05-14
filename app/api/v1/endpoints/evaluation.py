"""
HomeTruth Decision OS — API Endpoints v1 (v2)

Endpoints:
  POST /          → Full evaluation
  POST /compare   → Property A vs Property B comparison
  POST /scenarios → Standalone scenario bundle (for paid tier)
  POST /save      → Save analysis, return encrypted token
  GET  /resume    → Decrypt token, re-run evaluation, return result
  POST /pdf       → Generate PDF report (free: 2-page summary, paid: 13-page full)
  POST /advise    → AI advisory layer — conversational trade-off analysis

Design:
  - All endpoints are stateless and horizontally scalable.
  - Validation errors → HTTP 422.
  - Engine errors     → HTTP 400 with user-friendly message.
  - output_tier is respected: "free" suppresses heavy fields.
  - Rate limiting and auth are handled at the API gateway layer (not here).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.models.schemas.evaluation import (
    EvaluationComparisonRequest,
    EvaluationRequest,
    EvaluationResult,
    PropertyComparisonSummary,
    VerdictEnum,
)
from app.services import evaluator as ev
from app.services.comparison import build_comparison
from app.services.persistence import create_save_payload, load_save_payload
from app.services.pdf_report import generate_free_pdf, generate_paid_pdf
from app.services.stress_scenarios import run_all_scenarios
from app.services.utils import fmt_inr

router = APIRouter()


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _strip_paid_fields(result: EvaluationResult) -> Dict[str, Any]:
    """
    Free tier output: strip heavy paid-only fields.

    FREE includes: verdict, explanation, confidence, Layer1+2,
      top 3 recs, top 5 risks, bank_eligibility_note, payment_coverage,
      input_quality_warnings.

    PAID additionally includes: full phase_journey, all 10 recs,
      all stress scenarios, Layer3+4+5, can_proceed_if, hard_gates,
      rent_overlap_danger, corpus_feasibility_gaps, buffer journey,
      full tax breakdown, opportunity_cost_note.
    """
    d = result.dict()
    # Strip paid-only heavy fields
    d.pop("phase_journey", None)
    d.pop("cash_flow_series", None)
    d.pop("emergency_buffer_journey", None)
    d.pop("corpus_feasibility_gaps", None)
    d.pop("rent_overlap_danger", None)
    d.pop("opportunity_cost_note", None)
    d.pop("layer3", None)
    d.pop("layer4", None)
    d.pop("layer5", None)
    d["can_proceed_if"] = []
    d["hard_gates"] = []
    d["recommendations_ranked"] = d.get("recommendations_ranked", [])[:3]
    d["recommendations"] = d.get("recommendations", [])[:3]
    d["stress_scenarios"] = []
    d["tax_benefits"] = {}
    d["risks"] = d.get("risks", [])[:5]
    d["upgrade_prompt"] = (
        "Upgrade to HomeTruth Full Analysis for: complete month-by-month journey, "
        "all stress scenarios, 'Can Proceed If' with ₹ thresholds, "
        "rent+EMI overlap danger analysis, and PDF report."
    )
    return d


# ─────────────────────────────────────────────────────────────────────────────
# POST / — Full evaluation
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/", response_model=EvaluationResult)
async def evaluate_home_purchase(request: EvaluationRequest):
    """
    Main evaluation endpoint.
    output_tier="free"  → summary result (no full journey, no scenarios)
    output_tier="paid"  → complete result with all fields
    """
    try:
        result = ev.evaluate(request)
        if request.output_tier == "free":
            # Return dict with paid fields stripped for free tier
            return _strip_paid_fields(result)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)})
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Evaluation failed. Please verify your inputs and try again.",
        )


# ─────────────────────────────────────────────────────────────────────────────
# POST /compare — Property A vs B comparison (item 47)
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/compare")
async def compare_properties(request: EvaluationComparisonRequest):
    """
    Run full evaluation for both properties and return a structured diff.
    The safer property is determined by worst-phase safety, not price.
    """
    try:
        result_a = ev.evaluate(request.property_a)
        result_b = ev.evaluate(request.property_b)
        comparison = build_comparison(result_a, result_b)
        return {
            "property_a":    result_a.dict(),
            "property_b":    result_b.dict(),
            "comparison":    comparison.dict(),
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)})
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Comparison failed. Please verify both property inputs.",
        )


# ─────────────────────────────────────────────────────────────────────────────
# POST /scenarios — Standalone scenario bundle (paid tier)
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/scenarios")
async def run_scenarios(request: EvaluationRequest):
    """
    Run all stress scenarios (rate, delay, income shock) standalone.
    Returns base verdict + list of scenario results.
    Useful for frontend to display what-if analysis separately.
    """
    try:
        result   = ev.evaluate(request)
        scenarios = run_all_scenarios(request, result.verdict)
        return {
            "base_verdict":  result.verdict,
            "base_worst_stress": result.worst_stress_ratio,
            "scenarios":     [s.dict() for s in scenarios],
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)})
    except Exception:
        raise HTTPException(status_code=400, detail="Scenario run failed.")


# ─────────────────────────────────────────────────────────────────────────────
# POST /save — Save analysis, return encrypted token (item 49)
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/save")
async def save_analysis(request: EvaluationRequest):
    """
    Save a copy of the evaluation request as an encrypted token.
    Client stores: analysis_id (in localStorage) + encrypted_token (for shareable link).
    No PII is stored server-side.
    """
    try:
        payload = create_save_payload(request.dict())
        return {
            "analysis_id":     payload["analysis_id"],
            "encrypted_token": payload["encrypted_token"],
            "expires_at":      payload["expires_at"],
            "share_url_param": f"?data={payload['encrypted_token']}",
        }
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to save analysis.")


# ─────────────────────────────────────────────────────────────────────────────
# GET /resume — Decrypt token, re-run evaluation (item 49)
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/resume")
async def resume_analysis(data: str = Query(..., description="Encrypted analysis token from saved link")):
    """
    Decrypt a saved analysis token and re-run evaluation with stored inputs.
    Result is flagged as recalculated_from_saved=True so UI can inform the user.
    Inputs may have been entered weeks ago — verdict uses the current engine version.
    """
    try:
        stored_request_dict = load_save_payload(data)
        if not stored_request_dict:
            raise HTTPException(
                status_code=410,
                detail="This saved analysis has expired or is invalid. Please run a new evaluation.",
            )
        # Reconstruct request and re-run
        req = EvaluationRequest(**stored_request_dict)
        result = ev.evaluate(req)
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=400, detail="Failed to resume analysis.")


# ─────────────────────────────────────────────────────────────────────────────
# POST /pdf — PDF report (free: summary, paid: full)
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/pdf")
async def evaluate_pdf(request: EvaluationRequest):
    """
    Generate a PDF report.
    Free tier: 2-page verdict summary with upgrade prompt.
    Paid tier: full 13-page report per BRD §21 specification.
    """
    try:
        result = ev.evaluate(request)

        if request.output_tier == "paid":
            prop_name = (
                f"{request.property_details.property_type.replace('_', ' ').title()} Property"
            )
            pdf_bytes = generate_paid_pdf(request, result, property_name=prop_name)
            filename = f"HomeTruth_Report_{request.property_details.property_type}_{datetime.utcnow().strftime('%Y%m%d')}.pdf"
        else:
            pdf_bytes = generate_free_pdf(result)
            filename = "HomeTruth_Verdict_Summary.pdf"

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=400, detail="PDF generation failed.")


# ─────────────────────────────────────────────────────────────────────────────
# POST /advise — AI advisory layer (BRD: conversational trade-off analysis)
# ─────────────────────────────────────────────────────────────────────────────

class AdvisoryMessage(BaseModel):
    role: str = Field(..., description="user | assistant")
    content: str


class AdvisoryRequest(BaseModel):
    """
    Conversational advisory request.

    The client sends the full evaluation result (as a compact summary dict)
    plus the conversation history so the advisor has full context.
    The question is the user's latest message.

    No external LLM is called — the advisor is a deterministic rule-based
    engine that maps question intent to pre-computed result fields.
    This keeps the system stateless, free, and privacy-safe.
    """
    result_summary: Dict[str, Any] = Field(..., description="Compact evaluation result dict")
    history: List[AdvisoryMessage] = Field(default_factory=list, description="Prior conversation turns")
    question: str = Field(..., description="User's current question")


def _rule_based_advisor(question: str, result: Dict[str, Any]) -> str:
    """
    Deterministic advisory engine.

    Maps question keywords to specific result fields and generates a
    contextual, quantified response. No LLM required — all answers are
    derived from the evaluation result already computed.

    Intent categories:
      emi / loan / rate     → loan_summary, stress_test
      buffer / savings      → emergency_buffer_journey, savings_after_purchase
      rent / overlap        → rent_overlap_danger, loan_summary
      delay / possession    → stress_scenarios (delay type)
      income / job / shock  → stress_scenarios (income/compound type)
      recommend / improve   → recommendations_ranked
      verdict / score       → layer1, layer2, score
      tax / 80c / 24b       → tax_benefits, tax_note
      cost / total          → total_cost, cost_breakdown
      compare / vs          → prompt to use compare feature
      default               → general summary
    """
    q = question.lower()
    ls = result.get("loan_summary") or {}
    l1 = result.get("layer1") or {}
    l2 = result.get("layer2") or {}
    l5 = result.get("layer5") or {}
    recs = result.get("recommendations_ranked") or []
    scenarios = result.get("stress_scenarios") or []
    tax = result.get("tax_benefits") or {}
    cb = result.get("cost_breakdown") or {}
    verdict = result.get("verdict", "")
    score = result.get("score", 0)

    def inr(v):
        try:
            return fmt_inr(float(v))
        except Exception:
            return f"₹{v:,.0f}" if v else "₹0"

    # ── EMI / loan / rate ─────────────────────────────────────────────────────
    if any(w in q for w in ["emi", "loan", "rate", "interest", "tenure", "foir"]):
        emi = ls.get("emi", 0)
        principal = ls.get("principal", 0)
        foir = ls.get("foir", 0)
        stress_emi = (result.get("stress_test") or {}).get("stress_emi_2pct", 0)
        emi_inc = (result.get("stress_test") or {}).get("emi_increase_2pct", 0)
        pre_emi = ls.get("pre_emi_peak", 0)
        return (
            f"Your home loan is {inr(principal)} at the rate you entered. "
            f"Full EMI after possession: **{inr(emi)}/month**. "
            f"Your FOIR (EMI-to-income ratio) is **{foir:.1f}%** — "
            f"{'within the typical bank limit of 55%' if foir <= 55 else 'above the typical bank limit of 55%, which may affect loan approval'}. "
            f"During construction, peak pre-EMI is **{inr(pre_emi)}/month**. "
            f"If rates rise by 2%, your EMI would increase by **{inr(emi_inc)}/month** to {inr(stress_emi)}. "
            f"{'Consider fixing your rate or building a buffer for rate hikes.' if foir > 45 else 'Your FOIR leaves reasonable headroom for rate increases.'}"
        )

    # ── Buffer / savings / corpus ─────────────────────────────────────────────
    if any(w in q for w in ["buffer", "saving", "corpus", "emergency", "liquid"]):
        buf = ls.get("emergency_buffer_remaining_months", 0)
        buf_target = ls.get("emergency_buffer_required_months", 4)
        savings_after = result.get("savings_after_purchase", 0)
        status = "strong" if buf >= 6 else ("acceptable" if buf >= 3 else "dangerously low")
        return (
            f"After all upfront payments, your estimated liquid corpus is **{inr(savings_after)}**. "
            f"This covers approximately **{buf:.1f} months** of essential outflow — "
            f"your target is {buf_target:.0f} months, so your buffer is **{status}**. "
            f"{'You have a comfortable safety net.' if buf >= 6 else 'Consider building your buffer before booking — aim for at least 6 months of essential outflow in liquid savings.'}"
        )

    # ── Rent / overlap ────────────────────────────────────────────────────────
    if any(w in q for w in ["rent", "overlap", "shifting", "possession"]):
        rod = result.get("rent_overlap_danger") or {}
        rent_before = ls.get("rent_before_possession", 0)
        rent_after = ls.get("rent_after_possession", 0)
        overlap_m = rod.get("months", 0)
        is_dangerous = rod.get("is_dangerous", False)
        min_surplus = rod.get("min_surplus", 0)
        return (
            f"You're currently paying **{inr(rent_before)}/month** in rent. "
            f"{'After possession, rent stops.' if rent_after == 0 else f'After possession, rent continues at {inr(rent_after)}/month.'} "
            f"The rent+EMI overlap window is **{overlap_m} month(s)**. "
            + (
                f"⚠️ This overlap is your **most dangerous phase** — surplus drops to {inr(min_surplus)}/month during this window. "
                f"Reducing overlap to 1 month by planning interiors and shifting early would significantly improve your cash flow."
                if is_dangerous else
                f"The overlap is manageable — surplus stays positive during this window."
            )
        )

    # ── Delay / possession delay ──────────────────────────────────────────────
    if any(w in q for w in ["delay", "late", "construction", "builder"]):
        delay_scenarios = [s for s in scenarios if "delay" in s.get("scenario_name", "").lower()]
        if delay_scenarios:
            parts = []
            for s in delay_scenarios:
                change = "verdict changes to " + s["verdict_would_be"] if s["verdict_changes"] else "verdict unchanged"
                parts.append(f"**{s['scenario_name']}**: {s['key_change']} ({change})")
            return (
                "Possession delay stress scenarios from your analysis:\n\n"
                + "\n\n".join(parts)
                + "\n\nUnder-construction properties commonly face 6–12 month delays. "
                "If your builder has a history of delays, factor this into your buffer planning."
            )
        return (
            "No possession delay scenarios were run (this may be a ready-to-move property). "
            "For under-construction properties, always plan for a 6–12 month delay buffer."
        )

    # ── Income shock / job loss ───────────────────────────────────────────────
    if any(w in q for w in ["income", "job", "salary", "shock", "lose", "layoff", "compound"]):
        income_scenarios = [s for s in scenarios if any(w in s.get("scenario_name", "").lower() for w in ["income", "compound", "zero"])]
        if income_scenarios:
            parts = []
            for s in income_scenarios[:3]:
                change = "verdict changes to " + s["verdict_would_be"] if s["verdict_changes"] else "verdict holds"
                parts.append(f"**{s['scenario_name']}**: {s['key_change']} ({change})")
            return (
                "Income stress scenarios from your analysis:\n\n"
                + "\n\n".join(parts)
                + "\n\nThe compound scenarios (income drop + rate hike simultaneously) represent the most realistic crisis. "
                "If your plan holds under compound stress, you have strong financial resilience."
            )
        return "Income shock scenarios were not run. Re-run the evaluation with output_tier='paid' to see all stress scenarios."

    # ── Recommendations ───────────────────────────────────────────────────────
    if any(w in q for w in ["recommend", "improve", "fix", "what should", "how to", "action", "advice"]):
        if not recs:
            return "No specific recommendations were generated — your plan looks solid across all checks."
        top = recs[:3]
        parts = [f"{i+1}. **{r['action']}** — {r.get('why', '')} 💰 {r.get('rupee_impact', '')}" for i, r in enumerate(top)]
        return (
            f"Top {len(top)} recommendations for your situation:\n\n"
            + "\n\n".join(parts)
            + (f"\n\n{len(recs) - 3} more recommendations are available in the full verdict." if len(recs) > 3 else "")
        )

    # ── Tax ───────────────────────────────────────────────────────────────────
    if any(w in q for w in ["tax", "80c", "24b", "deduction", "regime", "saving"]):
        s24b = tax.get("section_24b", 0)
        s80c = tax.get("section_80c", 0)
        monthly = tax.get("monthly_benefit", 0)
        tax_note = result.get("tax_note", "")
        return (
            f"Under your tax regime, estimated annual deductions: "
            f"Section 24b (interest) = **{inr(s24b)}**, Section 80C (principal) = **{inr(s80c)}**. "
            f"This translates to approximately **{inr(monthly)}/month** in tax savings. "
            f"\n\n{tax_note}\n\n"
            "Note: Tax benefit is a secondary consideration — cash-flow safety comes first. "
            "Tax savings cannot convert a structurally unsafe plan into a safe one."
        )

    # ── Total cost / breakdown ────────────────────────────────────────────────
    if any(w in q for w in ["cost", "total", "gst", "stamp", "registration", "breakdown", "how much"]):
        total = result.get("total_cost", 0)
        parts = [f"- {k.replace('_', ' ').title()}: **{inr(v)}**" for k, v in cb.items() if v and v > 0]
        return (
            f"True total cost of this purchase: **{inr(total)}**\n\n"
            + "\n".join(parts)
            + "\n\nThis is the all-in cash commitment — not just the property price. "
            "The gap between base price and true total is typically 15–20% for under-construction properties."
        )

    # ── Verdict / score ───────────────────────────────────────────────────────
    if any(w in q for w in ["verdict", "score", "result", "safe", "proceed", "buy", "should i"]):
        reason = (l1.get("one_line_reason") or result.get("verdict_explanation") or "")
        worst_label = l2.get("worst_phase_label", "")
        worst_surplus = l2.get("surplus_at_worst", 0)
        can_if = (l5.get("can_proceed_if") or result.get("can_proceed_if") or [])[:2]
        hard_gates = (l5.get("hard_gates") or result.get("hard_gates") or [])[:2]
        response = (
            f"Your HomeTruth verdict is **{verdict}** (score: {score:.0f}/100).\n\n"
            f"{reason}\n\n"
            f"Worst phase: **{worst_label}** — surplus at worst: {inr(worst_surplus)}."
        )
        if hard_gates:
            response += "\n\n🚫 **Must resolve before proceeding:**\n" + "\n".join(f"- {g}" for g in hard_gates)
        if can_if:
            response += "\n\n✅ **Can proceed if:**\n" + "\n".join(f"- {c}" for c in can_if)
        return response

    # ── Compare ───────────────────────────────────────────────────────────────
    if any(w in q for w in ["compare", "vs", "versus", "other property", "alternative"]):
        return (
            "To compare two properties side by side, use the **Compare** feature at `/api/v1/evaluate/compare`. "
            "Submit both property evaluations and get a structured diff across 11 safety dimensions — "
            "including worst stress ratio, minimum buffer, peak outflow, and verdict. "
            "The cheaper property is not always the safer one."
        )

    # ── Default: general summary ──────────────────────────────────────────────
    emi = ls.get("emi", 0)
    buf = ls.get("emergency_buffer_remaining_months", 0)
    total = result.get("total_cost", 0)
    return (
        f"Your HomeTruth verdict is **{verdict}** (score: {score:.0f}/100). "
        f"True total cost: **{inr(total)}**. "
        f"Full EMI: **{inr(emi)}/month**. "
        f"Emergency buffer after purchase: **{buf:.1f} months**.\n\n"
        "You can ask me about: EMI & loan details, emergency buffer, rent overlap, "
        "possession delay risk, income shock scenarios, tax benefits, total cost breakdown, "
        "or what you should do to improve your situation."
    )


@router.post("/advise")
async def advise(request: AdvisoryRequest):
    """
    AI advisory layer — conversational trade-off analysis.

    Answers questions about the evaluation result using a deterministic
    rule-based engine. No external LLM is called — all answers are derived
    from the evaluation result already computed, keeping the system
    stateless, free, and privacy-safe.

    The client sends:
      - result_summary: the evaluation result dict (or a compact subset)
      - history: prior conversation turns for context
      - question: the user's current question

    Returns:
      - answer: the advisor's response (markdown-formatted)
      - suggested_questions: 3 follow-up questions based on the verdict
    """
    try:
        answer = _rule_based_advisor(request.question, request.result_summary)

        # Generate context-sensitive follow-up suggestions based on the question asked
        # and the result data — short, precise, no typing needed
        verdict = request.result_summary.get("verdict", "")
        ls = request.result_summary.get("loan_summary") or {}
        buf = ls.get("emergency_buffer_remaining_months", 999)
        foir = ls.get("foir", 0)
        q = request.question.lower()

        suggestions = []

        # Based on what was just asked, suggest the logical next question
        if any(w in q for w in ["emi", "loan", "rate"]):
            suggestions.append("What if rates rise by 2%?")
            suggestions.append("How tight is my FOIR?")
            suggestions.append("Show my cost breakdown")
        elif any(w in q for w in ["buffer", "saving", "corpus"]):
            suggestions.append("What if I lose my job for 3 months?")
            suggestions.append("How much buffer do I need?")
            suggestions.append("What should I fix first?")
        elif any(w in q for w in ["rent", "overlap"]):
            suggestions.append("How much can I save by reducing overlap?")
            suggestions.append("What is my worst month?")
            suggestions.append("Show my EMI details")
        elif any(w in q for w in ["recommend", "improve", "fix"]):
            suggestions.append("How much more down payment?")
            suggestions.append("What if I extend tenure?")
            suggestions.append("Show income shock scenarios")
        elif any(w in q for w in ["cost", "total", "breakdown"]):
            suggestions.append("What is my EMI?")
            suggestions.append("How safe is my buffer?")
            suggestions.append("What should I do to improve?")
        elif any(w in q for w in ["income", "shock", "job"]):
            suggestions.append("How long can my buffer survive?")
            suggestions.append("What if rates also rise?")
            suggestions.append("What should I fix first?")
        else:
            # Default context-sensitive suggestions
            if verdict in ("Think Carefully", "Reconsider"):
                suggestions.append("What should I fix first?")
                suggestions.append("How much more down payment?")
                suggestions.append("What is my worst month?")
            else:
                suggestions.append("What if rates rise by 2%?")
                suggestions.append("Show my cost breakdown")
                suggestions.append("What if I lose my job?")

        return {
            "answer": answer,
            "suggested_questions": suggestions[:3],
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Advisory failed: {str(exc)}")
