from fastapi import APIRouter, HTTPException, Response
from app.models.schemas.evaluation import EvaluationRequest, EvaluationResult
from app.services.evaluator import HomeBuyingEvaluator

router = APIRouter()

def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

def _sanitize_pdf_text(text: str) -> str:
    text = text.replace("₹", "INR ")
    return "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in text)

def _render_simple_pdf(title: str, lines: list[str]) -> bytes:
    sanitized_title = _sanitize_pdf_text(title)
    sanitized_lines = [_sanitize_pdf_text(line) for line in lines]

    y = 780
    line_height = 14
    max_lines = 50

    content_lines = [
        "BT",
        "/F1 14 Tf",
        "72 800 Td",
        f"({_pdf_escape(sanitized_title)}) Tj",
        "0 -24 Td",
        "/F1 10 Tf",
    ]
    for line in sanitized_lines[:max_lines]:
        content_lines.append(f"({_pdf_escape(line)}) Tj")
        content_lines.append(f"0 -{line_height} Td")
        y -= line_height
        if y < 60:
            break
    content_lines.append("ET")

    content_stream = "\n".join(content_lines).encode("utf-8")

    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Length " + str(len(content_stream)).encode("ascii") + b" >>\nstream\n" + content_stream + b"\nendstream")

    out = bytearray()
    out.extend(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

    offsets = [0]
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_start = len(out)
    out.extend(b"xref\n")
    out.extend(f"0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    out.extend(b"trailer\n")
    out.extend(f"<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode("ascii"))
    out.extend(b"startxref\n")
    out.extend(f"{xref_start}\n".encode("ascii"))
    out.extend(b"%%EOF\n")

    return bytes(out)

@router.post("/", response_model=EvaluationResult)
async def evaluate_home_purchase(
    request: EvaluationRequest
):
    try:
        result = HomeBuyingEvaluator.evaluate(request)
        return result
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail="Evaluation failed. Please verify your inputs and try again.")

@router.post("/pdf")
async def evaluate_home_purchase_pdf(request: EvaluationRequest):
    try:
        result = HomeBuyingEvaluator.evaluate(request)

        ls = result.loan_summary or {}
        lines = [
            f"Verdict: {result.verdict}",
            f"Score: {result.score:.0f}/100",
            f"Total Cost: INR {result.total_cost:,.0f}",
            f"Peak Monthly Commitment: INR {result.monthly_outflow_peak:,.0f}",
            f"FOIR: {ls.get('foir', 0):.1f}%",
            f"Emergency Buffer (remaining/target months): {ls.get('emergency_buffer_remaining_months', 0):.1f} / {ls.get('emergency_buffer_required_months', 0):.0f}",
            f"Pre-EMI Peak (construction): INR {ls.get('pre_emi_peak', 0):,.0f}",
            f"Post-possession Surplus: INR {ls.get('monthly_surplus_post_possession', 0):,.0f}",
            "",
            "Top Reasoning:",
        ]
        lines.extend([f"- {r}" for r in (result.reasoning or [])][:10])
        lines.append("")
        lines.append("Critical Risks:")
        lines.extend([f"- {r}" for r in (result.risks or [])][:10])
        lines.append("")
        lines.append("Recommendations:")
        lines.extend([f"- {r}" for r in (result.recommendations or [])][:10])

        pdf_bytes = _render_simple_pdf("HomeTruth Verdict Summary", lines)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": "attachment; filename=homeTruth_verdict.pdf"},
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception:
        raise HTTPException(status_code=400, detail="PDF generation failed. Please verify your inputs and try again.")
