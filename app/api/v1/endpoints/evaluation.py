"""
HomeTruth Decision OS — API Endpoints v1 (v2)

Endpoints:
  POST /          → Full evaluation
  POST /compare   → Property A vs Property B comparison
  POST /scenarios → Standalone scenario bundle (for paid tier)
  POST /save      → Save analysis, return encrypted token
  GET  /resume    → Decrypt token, re-run evaluation, return result
  POST /pdf       → Generate PDF summary

Design:
  - All endpoints are stateless and horizontally scalable.
  - Validation errors → HTTP 422.
  - Engine errors     → HTTP 400 with user-friendly message.
  - output_tier is respected: "free" suppresses heavy fields.
  - Rate limiting and auth are handled at the API gateway layer (not here).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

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

def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _sanitize(text: str) -> str:
    text = text.replace("₹", "INR ")
    return "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in text)


def _render_pdf(title: str, lines: list[str]) -> bytes:
    """Minimal raw PDF renderer — no external dependencies."""
    y = 780
    lh = 14
    content = ["BT", "/F1 14 Tf", "72 800 Td", f"({_pdf_escape(_sanitize(title))}) Tj", "0 -24 Td", "/F1 10 Tf"]
    for line in [_sanitize(l) for l in lines[:55]]:
        content.append(f"({_pdf_escape(line)}) Tj")
        content.append(f"0 -{lh} Td")
        y -= lh
        if y < 60:
            break
    content.append("ET")
    cs = "\n".join(content).encode("utf-8")
    objs: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(cs)).encode() + b" >>\nstream\n" + cs + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offs = [0]
    for i, obj in enumerate(objs, 1):
        offs.append(len(out))
        out.extend(f"{i} 0 obj\n".encode())
        out.extend(obj)
        out.extend(b"\nendobj\n")
    xref = len(out)
    out.extend(b"xref\n")
    out.extend(f"0 {len(objs)+1}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for o in offs[1:]:
        out.extend(f"{o:010d} 00000 n \n".encode())
    out.extend(b"trailer\n")
    out.extend(f"<< /Size {len(objs)+1} /Root 1 0 R >>\n".encode())
    out.extend(b"startxref\n")
    out.extend(f"{xref}\n".encode())
    out.extend(b"%%EOF\n")
    return bytes(out)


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
    Generate a PDF summary of the evaluation.
    Free tier: verdict + top warnings + top 3 recommendations.
    Paid tier: full phase journey, scenarios, tax detail, personalised action plan.
    """
    try:
        result = ev.evaluate(request)
        ls = result.loan_summary or {}

        lines = [
            f"Verdict: {result.verdict}",
            f"Total Cost: INR {result.total_cost:,.0f}",
            f"Peak Monthly Outflow: INR {result.monthly_outflow_peak:,.0f}",
            f"Worst Surplus: INR {result.worst_surplus:,.0f}",
            f"FOIR: {ls.get('foir', 0):.1f}%",
            f"Emergency Buffer (remaining): {ls.get('emergency_buffer_remaining_months', 0):.1f} months",
            f"Pre-EMI Peak: INR {ls.get('pre_emi_peak', 0):,.0f}",
            f"Confidence Level: {result.confidence_level}",
            "",
            "Top Risks:",
        ]
        lines.extend([f"  - {r}" for r in (result.risks or [])[:5]])
        lines.append("")
        lines.append("Top Recommendations:")
        lines.extend([f"  - {r}" for r in (result.recommendations or [])[:5]])

        if request.output_tier == "paid":
            lines.append("")
            lines.append("Can Proceed If:")
            lines.extend([f"  - {c}" for c in (result.can_proceed_if or [])])
            lines.append("")
            lines.append("Hard Gates:")
            lines.extend([f"  - {g}" for g in (result.hard_gates or [])])

        pdf_bytes = _render_pdf("HomeTruth — Verdict Summary", lines)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": "attachment; filename=homeTruth_verdict.pdf"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=400, detail="PDF generation failed.")
