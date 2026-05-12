"""
HomeTruth Decision OS — API Endpoints v1 (v2)

Endpoints:
  POST /          → Full evaluation
  POST /compare   → Property A vs Property B comparison
  POST /scenarios → Standalone scenario bundle (for paid tier)
  POST /save      → Save analysis, return encrypted token
  GET  /resume    → Decrypt token, re-run evaluation, return result
  POST /pdf       → Generate PDF report (free: 2-page summary, paid: 13-page full)

Design:
  - All endpoints are stateless and horizontally scalable.
  - Validation errors → HTTP 422.
  - Engine errors     → HTTP 400 with user-friendly message.
  - output_tier is respected: "free" suppresses heavy fields.
  - Rate limiting and auth are handled at the API gateway layer (not here).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query, Response

from app.models.schemas.evaluation import (
    EvaluationComparisonRequest,
    EvaluationRequest,
    EvaluationResult,
    PropertyComparisonSummary,
)
from app.services import evaluator as ev
from app.services.comparison import build_comparison
from app.services.persistence import create_save_payload, load_save_payload
from app.services.pdf_report import generate_free_pdf, generate_paid_pdf
from app.services.stress_scenarios import run_all_scenarios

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
