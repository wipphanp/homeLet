"""
HomeTruth Decision OS — 13-Page Paid PDF Report Generator

BRD §21 page-by-page specification:
  Page  1  Cover
  Page  2  Property Summary (cost breakdown)
  Page  3  Financial Snapshot
  Page  4  Affordability Verdict
  Page  5  Affordability Journey
  Page  6  Tranche-by-Tranche Analysis
  Page  7  Month-by-Month Cash Flow (yearly summary)
  Page  8  Tax Benefit Schedule
  Page  9  Scenario Analysis (tenure variations)
  Page 10  Down Payment Sensitivity
  Page 11  Stress Testing
  Page 12  Your Action Plan
  Page 13  Disclaimer & Legal

Uses ReportLab for reliable server-side PDF generation.
All monetary amounts are in Indian Rupees (₹).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm, mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from app.models.schemas.evaluation import (
    EvaluationRequest,
    EvaluationResult,
    VerdictEnum,
)
from app.services.engine import _emi

# ─────────────────────────────────────────────────────────────────────────────
# Brand colours
# ─────────────────────────────────────────────────────────────────────────────

BRAND_GREEN   = colors.HexColor("#22C55E")
BRAND_AMBER   = colors.HexColor("#F59E0B")
BRAND_RED     = colors.HexColor("#EF4444")
BRAND_DARK    = colors.HexColor("#1E293B")
BRAND_LIGHT   = colors.HexColor("#F8FAFC")
BRAND_MUTED   = colors.HexColor("#64748B")
BRAND_ACCENT  = colors.HexColor("#3B82F6")

VERDICT_COLORS = {
    VerdictEnum.GOOD_TO_GO:      BRAND_GREEN,
    VerdictEnum.THINK_CAREFULLY: BRAND_AMBER,
    VerdictEnum.RECONSIDER:      BRAND_RED,
}

PAGE_W, PAGE_H = A4

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _inr(value: float, short: bool = False) -> str:
    """Format as Indian Rupees with lakh/crore abbreviation or full commas."""
    if short:
        abs_v = abs(value)
        sign = "-" if value < 0 else ""
        if abs_v >= 1_00_00_000:
            return f"{sign}₹{abs_v / 1_00_00_000:.2f} Cr"
        if abs_v >= 1_00_000:
            return f"{sign}₹{abs_v / 1_00_000:.2f} L"
        return f"{sign}₹{abs_v:,.0f}"
    sign = "-" if value < 0 else ""
    abs_v = abs(value)
    s = f"{abs_v:,.0f}"
    return f"{sign}₹{s}"


def _pct(value: float) -> str:
    return f"{value:.1f}%"


def _verdict_label(v: VerdictEnum) -> str:
    return v.value if hasattr(v, "value") else str(v)


def _safe_str(text: Any) -> str:
    """Escape XML entities for ReportLab Paragraph."""
    s = str(text) if text is not None else ""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ─────────────────────────────────────────────────────────────────────────────
# Styles
# ─────────────────────────────────────────────────────────────────────────────

_base = getSampleStyleSheet()

STYLE_TITLE = ParagraphStyle(
    "PDFTitle", parent=_base["Heading1"],
    fontSize=22, leading=28, textColor=BRAND_DARK,
    spaceAfter=6,
)
STYLE_H1 = ParagraphStyle(
    "PDFH1", parent=_base["Heading1"],
    fontSize=16, leading=20, textColor=BRAND_DARK,
    spaceAfter=8, spaceBefore=4,
)
STYLE_H2 = ParagraphStyle(
    "PDFH2", parent=_base["Heading2"],
    fontSize=12, leading=16, textColor=BRAND_DARK,
    spaceAfter=6,
)
STYLE_BODY = ParagraphStyle(
    "PDFBody", parent=_base["Normal"],
    fontSize=9, leading=13, textColor=BRAND_DARK,
)
STYLE_SMALL = ParagraphStyle(
    "PDFSmall", parent=_base["Normal"],
    fontSize=7.5, leading=10, textColor=BRAND_MUTED,
)
STYLE_VERDICT = ParagraphStyle(
    "PDFVerdict", parent=_base["Heading1"],
    fontSize=28, leading=34, alignment=1,
)
STYLE_CENTER = ParagraphStyle(
    "PDFCenter", parent=_base["Normal"],
    fontSize=10, leading=14, alignment=1, textColor=BRAND_DARK,
)
STYLE_COVER_TITLE = ParagraphStyle(
    "PDFCoverTitle", parent=_base["Title"],
    fontSize=26, leading=34, alignment=1, textColor=BRAND_DARK,
    spaceAfter=12,
)
STYLE_COVER_SUB = ParagraphStyle(
    "PDFCoverSub", parent=_base["Normal"],
    fontSize=12, leading=16, alignment=1, textColor=BRAND_MUTED,
)

# ─────────────────────────────────────────────────────────────────────────────
# Table helper
# ─────────────────────────────────────────────────────────────────────────────

_TABLE_STYLE_BASE = TableStyle([
    ("BACKGROUND",   (0, 0), (-1, 0),  BRAND_DARK),
    ("TEXTCOLOR",    (0, 0), (-1, 0),  colors.white),
    ("FONTSIZE",     (0, 0), (-1, 0),  9),
    ("FONTSIZE",     (0, 1), (-1, -1), 8),
    ("BOTTOMPADDING",(0, 0), (-1, 0),  6),
    ("TOPPADDING",   (0, 0), (-1, 0),  6),
    ("BOTTOMPADDING",(0, 1), (-1, -1), 4),
    ("TOPPADDING",   (0, 1), (-1, -1), 4),
    ("GRID",         (0, 0), (-1, -1), 0.5, colors.Color(0.85, 0.85, 0.85)),
    ("VALIGN",       (0, 0), (-1, -1), "MIDDLE"),
    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [BRAND_LIGHT, colors.white]),
])


def _make_table(
    data: List[List[str]],
    col_widths: Optional[List[float]] = None,
    right_align_from: int = 1,
) -> Table:
    """Build a styled table. Right-aligns numeric columns from the given index."""
    t = Table(data, colWidths=col_widths, repeatRows=1)
    style_cmds = list(_TABLE_STYLE_BASE.getCommands())
    if right_align_from is not None:
        style_cmds.append(("ALIGN", (right_align_from, 0), (-1, -1), "RIGHT"))
    t.setStyle(TableStyle(style_cmds))
    return t


# ─────────────────────────────────────────────────────────────────────────────
# Page decorations (header / footer)
# ─────────────────────────────────────────────────────────────────────────────

_FOOTER_DISCLAIMER = (
    "This report is for informational purposes only and does not constitute "
    "financial, legal, tax, or investment advice. Based on user-provided data."
)

_REPORT_ID = ""
_GENERATION_TS = ""


def _on_page(canvas, doc):
    """Draw header + footer on every content page."""
    canvas.saveState()
    # Header line
    canvas.setStrokeColor(BRAND_ACCENT)
    canvas.setLineWidth(1.2)
    canvas.line(2 * cm, PAGE_H - 1.8 * cm, PAGE_W - 2 * cm, PAGE_H - 1.8 * cm)
    canvas.setFont("Helvetica-Bold", 8)
    canvas.setFillColor(BRAND_DARK)
    canvas.drawString(2 * cm, PAGE_H - 1.6 * cm, "HomeTruth — Your Home Buying Financial Report")
    # Footer
    canvas.setFont("Helvetica", 6.5)
    canvas.setFillColor(BRAND_MUTED)
    canvas.drawString(2 * cm, 1.2 * cm, _FOOTER_DISCLAIMER[:110])
    canvas.drawRightString(PAGE_W - 2 * cm, 1.2 * cm, f"Page {doc.page}")
    canvas.restoreState()


def _on_cover_page(canvas, doc):
    """Cover page has no header/footer."""
    pass


# ─────────────────────────────────────────────────────────────────────────────
# Page builders — each returns a list of flowables
# ─────────────────────────────────────────────────────────────────────────────

def _page_1_cover(
    req: EvaluationRequest, res: EvaluationResult,
    report_id: str, gen_ts: str,
) -> List:
    """Page 1: Cover page with verdict badge."""
    prop_name = (
        f"{req.property_details.property_type.replace('_', ' ').title()} Property"
    )
    verdict_color = VERDICT_COLORS.get(res.verdict, BRAND_DARK)

    elements: List = []
    elements.append(Spacer(1, 6 * cm))
    elements.append(Paragraph("HomeTruth", STYLE_COVER_TITLE))
    elements.append(Spacer(1, 0.5 * cm))
    elements.append(
        Paragraph("Your Home Buying Financial Report", STYLE_COVER_SUB)
    )
    elements.append(Spacer(1, 1.5 * cm))
    elements.append(Paragraph(_safe_str(prop_name), STYLE_CENTER))
    elements.append(Spacer(1, 0.4 * cm))
    elements.append(
        Paragraph(f"Analysis Date: {gen_ts}", STYLE_CENTER)
    )
    elements.append(Spacer(1, 1.5 * cm))

    # Verdict badge as a coloured table cell
    badge_data = [[_verdict_label(res.verdict)]]
    badge = Table(badge_data, colWidths=[8 * cm], rowHeights=[1.6 * cm])
    badge.setStyle(TableStyle([
        ("BACKGROUND",  (0, 0), (-1, -1), verdict_color),
        ("TEXTCOLOR",   (0, 0), (-1, -1), colors.white),
        ("ALIGN",       (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",      (0, 0), (-1, -1), "MIDDLE"),
        ("FONTSIZE",    (0, 0), (-1, -1), 20),
        ("ROUNDEDCORNERS", [8, 8, 8, 8]),
    ]))
    elements.append(badge)

    elements.append(Spacer(1, 1 * cm))
    elements.append(
        Paragraph("Prepared exclusively for you.", STYLE_CENTER)
    )
    elements.append(Spacer(1, 2 * cm))
    elements.append(
        Paragraph(
            f"<font size=7 color='#64748B'>Report ID: {report_id}</font>",
            STYLE_CENTER,
        )
    )
    elements.append(NextPageTemplate("content"))
    elements.append(PageBreak())
    return elements


def _page_2_property_summary(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 2: Property cost breakdown."""
    cb = res.cost_breakdown
    pd_ = req.property_details
    elements: List = []
    elements.append(Paragraph("Property Summary", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    # Property info
    info_rows = [
        ["Attribute", "Value"],
        ["Property Type", pd_.property_type.replace("_", " ").title()],
        ["Purpose", pd_.purpose.replace("_", " ").title()],
        ["Base Price", _inr(pd_.base_price)],
    ]
    if pd_.carpet_area_sqft:
        info_rows.append(["Carpet Area", f"{pd_.carpet_area_sqft:,.0f} sq ft"])
    info_rows.append(["Interiors", pd_.interiors_mode.title()])
    if req.timeline_details.possession_in_months > 0:
        info_rows.append(
            ["Possession In", f"{req.timeline_details.possession_in_months} months"]
        )
    elements.append(_make_table(info_rows, col_widths=[7 * cm, 10 * cm]))
    elements.append(Spacer(1, 0.6 * cm))

    # Cost breakdown table
    elements.append(Paragraph("Cost Breakdown", STYLE_H2))
    cost_rows = [["Component", "Amount"]]
    for label, key in [
        ("Base Price", "property_price"),
        ("GST on Property", "gst_on_property"),
        ("Other Charges", "other_charges"),
        ("GST on Other Charges", "gst_on_other_charges"),
        ("Stamp Duty", "stamp_duty"),
        ("Registration", "registration"),
        ("Interiors Estimate", "interiors_estimate"),
    ]:
        val = cb.get(key, 0)
        if val > 0:
            cost_rows.append([label, _inr(val)])
    cost_rows.append(["Total Cost", _inr(cb.get("total_cash_you_will_pay", 0))])

    t = _make_table(cost_rows, col_widths=[10 * cm, 7 * cm])
    # Bold last row
    t.setStyle(TableStyle([
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E2E8F0")),
    ]))
    elements.append(t)
    elements.append(PageBreak())
    return elements


def _page_3_financial_snapshot(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 3: Income vs obligations snapshot."""
    fc = req.financial_context
    ld = req.loan_details
    ls = res.loan_summary or {}
    elements: List = []
    elements.append(Paragraph("Financial Snapshot", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    income = fc.monthly_salary + fc.other_monthly_income
    spouse = fc.spouse_income
    total_income = income + spouse

    # Income breakdown
    elements.append(Paragraph("Monthly Income", STYLE_H2))
    inc_rows = [["Source", "Amount"]]
    inc_rows.append(["Primary Salary", _inr(fc.monthly_salary)])
    if fc.other_monthly_income > 0:
        inc_rows.append(["Other Income", _inr(fc.other_monthly_income)])
    if spouse > 0:
        stab = fc.spouse_income_stability
        label = f"Spouse Income ({stab})"
        inc_rows.append([label, _inr(spouse)])
    if fc.salary_growth_percent > 0:
        inc_rows.append(["Annual Growth", _pct(fc.salary_growth_percent)])
    inc_rows.append(["Total Monthly Income", _inr(total_income)])
    elements.append(_make_table(inc_rows, col_widths=[10 * cm, 7 * cm]))
    elements.append(Spacer(1, 0.5 * cm))

    # Obligations
    elements.append(Paragraph("Monthly Obligations", STYLE_H2))
    obl_rows = [["Obligation", "Amount"]]
    existing_emi_total = (
        sum(e.emi_amount for e in fc.existing_emi_list)
        if fc.existing_emi_list else fc.existing_emis
    )
    if existing_emi_total > 0:
        obl_rows.append(["Existing EMIs", _inr(existing_emi_total)])
    if fc.current_monthly_rent > 0:
        obl_rows.append(["Current Rent", _inr(fc.current_monthly_rent)])
    living = income * (fc.monthly_living_expenses_percent / 100)
    obl_rows.append([f"Living Expenses ({fc.monthly_living_expenses_percent:.0f}%)", _inr(living)])

    emi_val = ls.get("emi", 0)
    pre_emi_peak = ls.get("pre_emi_peak", 0)
    if emi_val > 0:
        obl_rows.append(["New Home Loan EMI", _inr(emi_val)])
    if pre_emi_peak > 0:
        obl_rows.append(["Pre-EMI Peak", _inr(pre_emi_peak)])
    elements.append(_make_table(obl_rows, col_widths=[10 * cm, 7 * cm]))
    elements.append(Spacer(1, 0.5 * cm))

    # Key metrics
    elements.append(Paragraph("Key Metrics", STYLE_H2))
    metrics_rows = [["Metric", "Value", "Status"]]
    foir = ls.get("foir", 0)
    foir_status = "OK" if foir <= 55 else "High"
    metrics_rows.append(["FOIR", _pct(foir), foir_status])

    surplus_post = ls.get("monthly_surplus_post_possession", 0)
    surplus_status = "Positive" if surplus_post >= 0 else "Deficit"
    metrics_rows.append(["Net Surplus (post-possession)", _inr(surplus_post), surplus_status])

    buf_rem = ls.get("emergency_buffer_remaining_months", 0)
    buf_status = "Strong" if buf_rem >= 6 else ("OK" if buf_rem >= 3 else "Weak")
    metrics_rows.append(["Emergency Buffer", f"{buf_rem:.1f} months", buf_status])

    metrics_rows.append(["Liquid Savings", _inr(fc.liquid_savings), ""])
    elements.append(
        _make_table(metrics_rows, col_widths=[7 * cm, 5 * cm, 5 * cm])
    )
    elements.append(PageBreak())
    return elements


def _page_4_verdict(
    res: EvaluationResult,
) -> List:
    """Page 4: Full-page verdict banner + explanation."""
    elements: List = []
    elements.append(Paragraph("Affordability Verdict", STYLE_H1))
    elements.append(Spacer(1, 1.5 * cm))

    verdict_color = VERDICT_COLORS.get(res.verdict, BRAND_DARK)

    # Large verdict banner
    banner_data = [[_verdict_label(res.verdict)]]
    banner = Table(banner_data, colWidths=[14 * cm], rowHeights=[2.5 * cm])
    banner.setStyle(TableStyle([
        ("BACKGROUND",  (0, 0), (-1, -1), verdict_color),
        ("TEXTCOLOR",   (0, 0), (-1, -1), colors.white),
        ("ALIGN",       (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",      (0, 0), (-1, -1), "MIDDLE"),
        ("FONTSIZE",    (0, 0), (-1, -1), 26),
        ("FONTNAME",    (0, 0), (-1, -1), "Helvetica-Bold"),
    ]))
    elements.append(banner)
    elements.append(Spacer(1, 1 * cm))

    # Explanation
    elements.append(
        Paragraph(_safe_str(res.verdict_explanation), STYLE_BODY)
    )
    elements.append(Spacer(1, 0.8 * cm))

    # Key numbers
    summary_rows = [["Metric", "Value"]]
    summary_rows.append(["Worst Stress Ratio", f"{res.worst_stress_ratio:.2%}"])
    ls = res.loan_summary or {}
    summary_rows.append(["FOIR at Peak", _pct(ls.get("foir", 0))])
    buf = ls.get("emergency_buffer_remaining_months", 0)
    summary_rows.append(["Emergency Buffer", f"{buf:.1f} months"])
    summary_rows.append(["Confidence", res.confidence_level])
    summary_rows.append(["Stress Duration", f"{res.stress_duration_months} months"])
    summary_rows.append(["Sustained Stress", "Yes" if res.is_sustained_stress else "No"])
    elements.append(_make_table(summary_rows, col_widths=[10 * cm, 7 * cm]))
    elements.append(Spacer(1, 0.6 * cm))

    # Layer 4: Why this verdict
    if res.layer4 and res.layer4.top_reasons:
        elements.append(Paragraph("Why This Verdict", STYLE_H2))
        for reason in res.layer4.top_reasons:
            elements.append(
                Paragraph(f"• {_safe_str(reason)}", STYLE_BODY)
            )
        elements.append(Spacer(1, 0.3 * cm))

    elements.append(PageBreak())
    return elements


def _page_5_journey(
    res: EvaluationResult,
) -> List:
    """Page 5: Affordability journey narrative + tabular summary."""
    elements: List = []
    elements.append(Paragraph("Affordability Journey", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    # Layer 3 narrative
    if res.layer3:
        for label, summary in zip(res.layer3.phase_labels, res.layer3.phase_summaries):
            elements.append(Paragraph(f"<b>{_safe_str(label)}</b>", STYLE_BODY))
            elements.append(Paragraph(_safe_str(summary), STYLE_BODY))
            elements.append(Spacer(1, 0.2 * cm))
    elements.append(Spacer(1, 0.4 * cm))

    # Key months table
    elements.append(Paragraph("Monthly Snapshot (Key Months)", STYLE_H2))
    journey = res.phase_journey or []
    if journey:
        # Sample ~20 key months to fit on page
        total_months = len(journey)
        if total_months <= 20:
            sampled = journey
        else:
            step = max(1, total_months // 18)
            indices = list(range(0, total_months, step))
            if total_months - 1 not in indices:
                indices.append(total_months - 1)
            # Always include worst month
            worst_idx = max(range(total_months), key=lambda i: journey[i].get("stress_ratio", 0))
            if worst_idx not in indices:
                indices.append(worst_idx)
            indices = sorted(set(indices))
            sampled = [journey[i] for i in indices]

        j_rows = [["Month", "Phase", "Income", "Outflow", "Surplus", "Stress"]]
        for p in sampled:
            stress = p.get("stress_ratio", 0)
            stress_flag = "⚠" if stress > 0.90 else ""
            j_rows.append([
                str(p.get("month", "")),
                _safe_str(p.get("phase_label", ""))[:20],
                _inr(p.get("income", 0), short=True),
                _inr(p.get("total_outflow", 0), short=True),
                _inr(p.get("surplus", 0), short=True),
                f"{stress:.0%} {stress_flag}",
            ])
        elements.append(
            _make_table(
                j_rows,
                col_widths=[1.5 * cm, 3.5 * cm, 3 * cm, 3 * cm, 3 * cm, 3 * cm],
            )
        )

    elements.append(PageBreak())
    return elements


def _page_6_tranche_analysis(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 6: Tranche-by-tranche analysis."""
    elements: List = []
    elements.append(Paragraph("Tranche-by-Tranche Analysis", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    pd_ = req.property_details
    steps = sorted(req.payment_journey.steps, key=lambda s: s.timing_months)
    journey = res.phase_journey or []

    data = [["Tranche", "Month", "Amount", "Source", "Outflow", "Surplus", "Signal"]]
    cumulative_loan = 0.0
    for s in steps:
        amt = (
            pd_.base_price * (s.percent or 0) / 100
            if s.value_type == "% of Property Price"
            else float(s.amount or 0)
        )
        if s.funding_source in ("Loan", "Mixed"):
            loan_part = s.mixed_loan_amount if s.funding_source == "Mixed" else amt
            cumulative_loan += loan_part

        # Find matching journey month
        match = next((p for p in journey if p["month"] == s.timing_months), None)
        outflow = _inr(match["total_outflow"], short=True) if match else "-"
        surplus_val = match["surplus"] if match else 0
        surplus = _inr(surplus_val, short=True) if match else "-"
        signal = "GO" if surplus_val >= 0 else "STRESS"

        data.append([
            _safe_str(s.step_type)[:22],
            str(s.timing_months),
            _inr(amt, short=True),
            s.funding_source,
            outflow,
            surplus,
            signal,
        ])

    elements.append(
        _make_table(
            data,
            col_widths=[3.5 * cm, 1.5 * cm, 2.5 * cm, 2 * cm, 2.5 * cm, 2.5 * cm, 2.5 * cm],
        )
    )
    elements.append(Spacer(1, 0.5 * cm))

    # Emergency buffer journey
    if res.emergency_buffer_journey:
        elements.append(Paragraph("Emergency Buffer at Key Milestones", STYLE_H2))
        buf_data = [["Month", "Phase", "Buffer (months)", "Corpus", "Status"]]
        for b in res.emergency_buffer_journey:
            buf_data.append([
                str(b.get("month", "")),
                _safe_str(b.get("label", ""))[:20],
                f"{b.get('buffer_months', 0):.1f}",
                _inr(b.get("corpus", 0), short=True),
                b.get("status", ""),
            ])
        elements.append(
            _make_table(
                buf_data,
                col_widths=[2 * cm, 4 * cm, 3.5 * cm, 4 * cm, 3.5 * cm],
            )
        )

    elements.append(PageBreak())
    return elements


def _page_7_cashflow(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 7: Yearly cash flow summary."""
    elements: List = []
    elements.append(Paragraph("Month-by-Month Cash Flow (Yearly Summary)", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    journey = res.phase_journey or []
    if not journey:
        elements.append(Paragraph("No journey data available.", STYLE_BODY))
        elements.append(PageBreak())
        return elements

    # Group by year (12-month blocks)
    ls = res.loan_summary or {}
    total_loan = ls.get("principal", 0)
    interest_rate = req.loan_details.interest_rate
    emi_monthly = ls.get("emi", 0)
    total_months = req.loan_details.tenure_years * 12

    # Build yearly table from journey data
    year_data = [["Year", "Avg Income", "Avg Outflow", "Avg Surplus", "Min Surplus", "Stress Months"]]
    year_num = 1
    for start in range(0, len(journey), 12):
        chunk = journey[start:start + 12]
        if not chunk:
            break
        avg_income = sum(p.get("income", 0) for p in chunk) / len(chunk)
        avg_outflow = sum(p.get("total_outflow", 0) for p in chunk) / len(chunk)
        avg_surplus = sum(p.get("surplus", 0) for p in chunk) / len(chunk)
        min_surplus = min(p.get("surplus", 0) for p in chunk)
        stress_m = sum(1 for p in chunk if p.get("stress_ratio", 0) > 0.90)

        year_data.append([
            f"Year {year_num}",
            _inr(avg_income, short=True),
            _inr(avg_outflow, short=True),
            _inr(avg_surplus, short=True),
            _inr(min_surplus, short=True),
            str(stress_m) if stress_m > 0 else "-",
        ])
        year_num += 1

    elements.append(
        _make_table(
            year_data,
            col_widths=[2 * cm, 3 * cm, 3 * cm, 3 * cm, 3 * cm, 3 * cm],
        )
    )
    elements.append(Spacer(1, 0.5 * cm))

    # Loan amortisation summary
    if total_loan > 0:
        elements.append(Paragraph("Loan Summary", STYLE_H2))
        loan_rows = [["Metric", "Value"]]
        loan_rows.append(["Loan Principal", _inr(total_loan)])
        loan_rows.append(["Interest Rate", _pct(interest_rate)])
        loan_rows.append(["Tenure", f"{req.loan_details.tenure_years} years"])
        loan_rows.append(["Monthly EMI", _inr(emi_monthly)])
        total_interest = ls.get("total_interest", max(0, emi_monthly * total_months - total_loan))
        loan_rows.append(["Total Interest", _inr(total_interest)])
        loan_rows.append(["Total Repayment", _inr(total_loan + total_interest)])
        elements.append(_make_table(loan_rows, col_widths=[10 * cm, 7 * cm]))

    elements.append(PageBreak())
    return elements


def _page_8_tax(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 8: Tax Benefit Schedule."""
    elements: List = []
    elements.append(Paragraph("Tax Benefit Schedule", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    tax = res.tax_benefits or {}
    fc = req.financial_context

    if fc.tax_regime == "new":
        elements.append(
            Paragraph(
                "You are on the <b>New Tax Regime</b>. Home loan deductions under "
                "Section 80C and Section 24(b) are not available.",
                STYLE_BODY,
            )
        )
        elements.append(Spacer(1, 0.4 * cm))
        elements.append(
            Paragraph(
                f"<b>Tip:</b> Under the old regime, your home loan could save you approximately "
                f"{_inr(tax.get('monthly_benefit', 0) * 12)} per year. Consider whether switching "
                f"regimes would benefit you overall.",
                STYLE_BODY,
            )
        )
    else:
        elements.append(
            Paragraph(
                f"Tax regime: <b>Old Regime</b> | Tax slab: <b>{fc.tax_slab_percent:.0f}%</b>",
                STYLE_BODY,
            )
        )
        elements.append(Spacer(1, 0.4 * cm))

        sec_24b = tax.get("section_24b", 0)
        sec_80c = tax.get("section_80c", 0)
        monthly_benefit = tax.get("monthly_benefit", 0)

        tax_rows = [["Deduction", "Annual Limit", "Your Claim", "Tax Saving"]]
        tax_rows.append([
            "Sec 24(b) — Interest",
            "₹2,00,000 (self-occ.)",
            _inr(sec_24b),
            _inr(sec_24b * fc.tax_slab_percent / 100),
        ])
        tax_rows.append([
            "Sec 80C — Principal",
            "₹1,50,000",
            _inr(sec_80c),
            _inr(sec_80c * fc.tax_slab_percent / 100),
        ])
        annual_saving = monthly_benefit * 12
        tax_rows.append([
            "Total Annual Saving",
            "",
            "",
            _inr(annual_saving),
        ])
        elements.append(_make_table(tax_rows, col_widths=[4.5 * cm, 4 * cm, 4 * cm, 4.5 * cm]))
        elements.append(Spacer(1, 0.5 * cm))

        # Multi-year projection
        elements.append(Paragraph("Projected Tax Savings Over Loan Life", STYLE_H2))
        ld = req.loan_details
        proj_rows = [["Year", "Sec 24(b)", "Sec 80C", "Annual Saving", "Cumulative"]]
        cumulative = 0.0
        for yr in range(1, min(ld.tenure_years + 1, 16)):
            yr_saving = annual_saving
            cumulative += yr_saving
            proj_rows.append([
                f"Year {yr}",
                _inr(sec_24b, short=True),
                _inr(sec_80c, short=True),
                _inr(yr_saving, short=True),
                _inr(cumulative, short=True),
            ])
        elements.append(
            _make_table(
                proj_rows,
                col_widths=[2 * cm, 3.5 * cm, 3.5 * cm, 3.5 * cm, 4.5 * cm],
            )
        )

    elements.append(Spacer(1, 0.4 * cm))
    elements.append(Paragraph(_safe_str(res.tax_note), STYLE_BODY))

    elements.append(PageBreak())
    return elements


def _page_9_scenarios(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 9: Scenario Analysis — tenure variations + user stress scenarios."""
    elements: List = []
    elements.append(Paragraph("Scenario Analysis", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    ld = req.loan_details
    ls = res.loan_summary or {}
    total_loan = ls.get("principal", 0)

    # Tenure comparison: -5 / current / +5
    if total_loan > 0 and ld.take_loan:
        elements.append(Paragraph("Tenure Comparison", STYLE_H2))

        tenure_options = []
        for delta in [-5, 0, 5]:
            t = ld.tenure_years + delta
            if t < 1 or t > 30:
                continue
            e = _emi(total_loan, ld.interest_rate, t)
            total_int = max(0, e * t * 12 - total_loan)
            total_cost = total_loan + total_int
            tenure_options.append((t, e, total_int, total_cost))

        ten_data = [["Metric"] + [f"{t} years" for t, _, _, _ in tenure_options]]
        ten_data.append(["Monthly EMI"] + [_inr(e) for _, e, _, _ in tenure_options])
        ten_data.append(["Total Interest"] + [_inr(ti) for _, _, ti, _ in tenure_options])
        ten_data.append(["Total Repayment"] + [_inr(tc) for _, _, _, tc in tenure_options])
        col_w = [4 * cm] + [4.3 * cm] * len(tenure_options)
        elements.append(_make_table(ten_data, col_widths=col_w))
        elements.append(Spacer(1, 0.5 * cm))

    # Stress scenarios from the engine
    if res.stress_scenarios:
        elements.append(Paragraph("Stress Scenario Results", STYLE_H2))
        sc_data = [["Scenario", "Worst Stress", "Worst Surplus", "Verdict", "Change?"]]
        for sc in res.stress_scenarios:
            sc_data.append([
                _safe_str(sc.scenario_name),
                f"{sc.worst_stress_ratio:.0%}",
                _inr(sc.worst_surplus, short=True),
                _verdict_label(sc.verdict_would_be),
                "Yes" if sc.verdict_changes else "No",
            ])
        elements.append(
            _make_table(
                sc_data,
                col_widths=[4.5 * cm, 3 * cm, 3 * cm, 3.5 * cm, 3 * cm],
            )
        )
        elements.append(Spacer(1, 0.3 * cm))
        for sc in res.stress_scenarios:
            if sc.key_change:
                elements.append(
                    Paragraph(
                        f"<b>{_safe_str(sc.scenario_name)}:</b> {_safe_str(sc.key_change)}",
                        STYLE_SMALL,
                    )
                )

    elements.append(PageBreak())
    return elements


def _page_10_dp_sensitivity(
    req: EvaluationRequest, res: EvaluationResult,
) -> List:
    """Page 10: Down Payment Sensitivity."""
    elements: List = []
    elements.append(Paragraph("Down Payment Sensitivity", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))
    elements.append(
        Paragraph(
            "What happens if you increase your down payment? A higher down payment "
            "reduces your loan amount and monthly EMI.",
            STYLE_BODY,
        )
    )
    elements.append(Spacer(1, 0.4 * cm))

    pd_ = req.property_details
    ld = req.loan_details
    fc = req.financial_context
    ls = res.loan_summary or {}
    total_loan_current = ls.get("principal", 0)
    total_cost = res.total_cost

    if not ld.take_loan or total_loan_current <= 0:
        elements.append(
            Paragraph("Not applicable — no loan taken.", STYLE_BODY)
        )
        elements.append(PageBreak())
        return elements

    current_dp = total_cost - total_loan_current
    income = fc.monthly_salary + fc.other_monthly_income + fc.spouse_income
    existing_emi = (
        sum(e.emi_amount for e in fc.existing_emi_list)
        if fc.existing_emi_list else fc.existing_emis
    )
    living = income * (fc.monthly_living_expenses_percent / 100)

    dp_data = [["Down Payment", "Loan Amount", "EMI", "Monthly Outflow", "Signal"]]

    for extra_pct in [0, 10, 20, 30, 40]:
        extra = total_cost * extra_pct / 100
        new_dp = current_dp + extra
        new_loan = max(0, total_cost - new_dp)
        if new_loan <= 0:
            new_emi = 0.0
        else:
            new_emi = _emi(new_loan, ld.interest_rate, ld.tenure_years)
        outflow = new_emi + existing_emi + living + fc.current_monthly_rent
        surplus = income - outflow
        signal = "GO" if surplus >= income * 0.05 else ("CAUTION" if surplus >= 0 else "NO-GO")

        label = "Current" if extra_pct == 0 else f"+{extra_pct}% ({_inr(extra, short=True)})"
        dp_data.append([
            label,
            _inr(new_loan, short=True),
            _inr(new_emi, short=True),
            _inr(outflow, short=True),
            signal,
        ])

    elements.append(
        _make_table(
            dp_data,
            col_widths=[4 * cm, 3.5 * cm, 3 * cm, 3.5 * cm, 3 * cm],
        )
    )
    elements.append(Spacer(1, 0.5 * cm))

    # Find which level brings to GO if currently not
    if res.verdict != VerdictEnum.GOOD_TO_GO:
        for extra_pct in [10, 20, 30, 40, 50]:
            extra = total_cost * extra_pct / 100
            new_loan = max(0, total_cost - current_dp - extra)
            if new_loan <= 0:
                new_emi = 0.0
            else:
                new_emi = _emi(new_loan, ld.interest_rate, ld.tenure_years)
            outflow = new_emi + existing_emi + living + fc.current_monthly_rent
            surplus = income - outflow
            if surplus >= income * 0.05:
                elements.append(
                    Paragraph(
                        f"<b>Tip:</b> Increasing your down payment by {extra_pct}% "
                        f"({_inr(extra, short=True)}) could bring your case closer to "
                        f"a comfortable position with monthly surplus of {_inr(surplus, short=True)}.",
                        STYLE_BODY,
                    )
                )
                break

    elements.append(PageBreak())
    return elements


def _page_11_stress(
    res: EvaluationResult,
) -> List:
    """Page 11: Stress Testing detail."""
    elements: List = []
    elements.append(Paragraph("Stress Testing", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    elements.append(
        Paragraph(
            "These scenarios test how your affordability changes under adverse conditions. "
            "For each scenario, we show which months become stressed and what it costs to survive.",
            STYLE_BODY,
        )
    )
    elements.append(Spacer(1, 0.4 * cm))

    scenarios = res.stress_scenarios or []
    if not scenarios:
        elements.append(Paragraph("No stress scenarios were run.", STYLE_BODY))
        elements.append(PageBreak())
        return elements

    # Group by type
    rate_scenarios = [s for s in scenarios if "rate" in s.scenario_name.lower()]
    delay_scenarios = [s for s in scenarios if "delay" in s.scenario_name.lower() or "possession" in s.scenario_name.lower()]
    income_scenarios = [s for s in scenarios if "income" in s.scenario_name.lower()]

    for group_name, group in [
        ("Interest Rate Shock", rate_scenarios),
        ("Possession Delay", delay_scenarios),
        ("Income Shock", income_scenarios),
    ]:
        if not group:
            continue
        elements.append(Paragraph(group_name, STYLE_H2))
        for sc in group:
            verdict_color_name = {
                VerdictEnum.GOOD_TO_GO: "green",
                VerdictEnum.THINK_CAREFULLY: "#F59E0B",
                VerdictEnum.RECONSIDER: "red",
            }.get(sc.verdict_would_be, "black")
            elements.append(
                Paragraph(
                    f"<b>{_safe_str(sc.scenario_name)}</b>: "
                    f"Verdict → <font color='{verdict_color_name}'>"
                    f"{_verdict_label(sc.verdict_would_be)}</font> | "
                    f"Worst surplus: {_inr(sc.worst_surplus, short=True)} | "
                    f"Buffer: {sc.buffer_at_worst:.1f} months",
                    STYLE_BODY,
                )
            )
            if sc.key_change:
                elements.append(
                    Paragraph(f"   → {_safe_str(sc.key_change)}", STYLE_SMALL)
                )
            elements.append(Spacer(1, 0.2 * cm))
        elements.append(Spacer(1, 0.3 * cm))

    elements.append(PageBreak())
    return elements


def _page_12_action_plan(
    res: EvaluationResult,
) -> List:
    """Page 12: Personalised action plan."""
    elements: List = []
    elements.append(Paragraph("Your Action Plan", STYLE_H1))
    elements.append(Spacer(1, 0.3 * cm))

    verdict_str = _verdict_label(res.verdict)

    if res.verdict == VerdictEnum.GOOD_TO_GO:
        elements.append(
            Paragraph(
                "Your home purchase looks financially viable. Here are optimisation tips "
                "to make your journey even smoother:",
                STYLE_BODY,
            )
        )
    elif res.verdict == VerdictEnum.THINK_CAREFULLY:
        elements.append(
            Paragraph(
                "Your home purchase is feasible but carries some risk. Here are specific "
                "actions to reduce the burden and improve your financial safety:",
                STYLE_BODY,
            )
        )
    else:
        elements.append(
            Paragraph(
                "Based on current inputs, this purchase would put significant strain on your finances. "
                "Consider these alternative pathways:",
                STYLE_BODY,
            )
        )
    elements.append(Spacer(1, 0.5 * cm))

    # Ranked recommendations
    recs = res.recommendations_ranked or []
    if recs:
        elements.append(Paragraph("Recommendations (ranked by impact)", STYLE_H2))
        rec_data = [["#", "Action", "Impact", "Priority"]]
        for i, r in enumerate(recs, 1):
            rec_data.append([
                str(i),
                _safe_str(r.get("action", ""))[:60],
                _safe_str(r.get("why", ""))[:50],
                _safe_str(r.get("priority", ""))[:10],
            ])
        elements.append(
            _make_table(
                rec_data,
                col_widths=[1 * cm, 7 * cm, 5.5 * cm, 3.5 * cm],
                right_align_from=None,
            )
        )
        elements.append(Spacer(1, 0.5 * cm))

    # Can proceed if
    if res.can_proceed_if:
        elements.append(Paragraph("You can proceed if...", STYLE_H2))
        for condition in res.can_proceed_if:
            elements.append(
                Paragraph(f"✓ {_safe_str(condition)}", STYLE_BODY)
            )
        elements.append(Spacer(1, 0.4 * cm))

    # Hard gates
    if res.hard_gates:
        elements.append(Paragraph("Must-address before proceeding", STYLE_H2))
        for gate in res.hard_gates:
            elements.append(
                Paragraph(f"✗ {_safe_str(gate)}", STYLE_BODY)
            )
        elements.append(Spacer(1, 0.4 * cm))

    # Risks
    if res.risks:
        elements.append(Paragraph("Key Risks", STYLE_H2))
        for risk in res.risks[:5]:
            elements.append(
                Paragraph(f"• {_safe_str(risk)}", STYLE_BODY)
            )

    elements.append(PageBreak())
    return elements


def _page_13_disclaimer(
    report_id: str, gen_ts: str,
) -> List:
    """Page 13: Disclaimer & Legal."""
    elements: List = []
    elements.append(Paragraph("Disclaimer &amp; Legal", STYLE_H1))
    elements.append(Spacer(1, 0.5 * cm))

    disclaimers = [
        (
            "All outputs, signals, recommendations, and reports generated by HomeTruth "
            "are indicative and educational in nature. They do not constitute financial, "
            "legal, tax, or investment advice."
        ),
        (
            "Users are strongly advised to consult a certified financial planner, chartered "
            "accountant, and/or legal advisor before making any property purchase or financial "
            "commitment."
        ),
        (
            "HomeTruth does not guarantee the accuracy of tax computations. Tax laws change "
            "frequently; the tool uses the rules known at the time of development."
        ),
        (
            "The paid report is a detailed analysis based on user-provided data only. "
            "Purchase of the report does not create a professional advisory relationship."
        ),
        (
            "HomeTruth assumes no liability for decisions made based on the output of this tool. "
            "All inputs are self-reported by the user — the quality and accuracy of the output "
            "depends on the quality and accuracy of the inputs."
        ),
        (
            "This report is a digitally delivered personalised document. Refund policy: "
            "non-refundable once successfully generated and made available for download, "
            "except in cases of payment error, duplicate payment, or corrupted report."
        ),
    ]

    for d in disclaimers:
        elements.append(Paragraph(f"• {d}", STYLE_BODY))
        elements.append(Spacer(1, 0.3 * cm))

    elements.append(Spacer(1, 1 * cm))
    elements.append(
        Paragraph(f"<b>Report ID:</b> {report_id}", STYLE_BODY)
    )
    elements.append(
        Paragraph(f"<b>Generated:</b> {gen_ts}", STYLE_BODY)
    )
    elements.append(Spacer(1, 0.5 * cm))
    elements.append(
        Paragraph(
            "For support or queries about this report, please contact us with "
            "your Report ID.",
            STYLE_SMALL,
        )
    )

    # No PageBreak at the end — this is the last page
    return elements


# ─────────────────────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────────────────────

def generate_paid_pdf(
    req: EvaluationRequest,
    res: EvaluationResult,
    property_name: Optional[str] = None,
) -> bytes:
    """
    Generate the full 13-page paid PDF report.

    Args:
        req:  The original evaluation request (for input data).
        res:  The evaluation result (for computed outputs).
        property_name:  Optional display name for the property.

    Returns:
        PDF file content as bytes.
    """
    global _REPORT_ID, _GENERATION_TS
    report_id = f"HT-{uuid.uuid4().hex[:12].upper()}"
    gen_ts = datetime.utcnow().strftime("%d %B %Y, %H:%M UTC")
    _REPORT_ID = report_id
    _GENERATION_TS = gen_ts

    buf = BytesIO()

    # Define page frames
    cover_frame = Frame(
        2 * cm, 2 * cm,
        PAGE_W - 4 * cm, PAGE_H - 4 * cm,
        id="cover",
    )
    content_frame = Frame(
        2 * cm, 2 * cm,
        PAGE_W - 4 * cm, PAGE_H - 4.5 * cm,
        id="content",
    )

    cover_template = PageTemplate(
        id="cover",
        frames=[cover_frame],
        onPage=_on_cover_page,
    )
    content_template = PageTemplate(
        id="content",
        frames=[content_frame],
        onPage=_on_page,
    )

    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        title="HomeTruth — Your Home Buying Financial Report",
        author="HomeTruth Decision OS",
        pageTemplates=[cover_template, content_template],
    )

    # Build all pages
    story: List = []
    story.extend(_page_1_cover(req, res, report_id, gen_ts))
    story.extend(_page_2_property_summary(req, res))
    story.extend(_page_3_financial_snapshot(req, res))
    story.extend(_page_4_verdict(res))
    story.extend(_page_5_journey(res))
    story.extend(_page_6_tranche_analysis(req, res))
    story.extend(_page_7_cashflow(req, res))
    story.extend(_page_8_tax(req, res))
    story.extend(_page_9_scenarios(req, res))
    story.extend(_page_10_dp_sensitivity(req, res))
    story.extend(_page_11_stress(res))
    story.extend(_page_12_action_plan(res))
    story.extend(_page_13_disclaimer(report_id, gen_ts))

    doc.build(story)

    return buf.getvalue()


def generate_free_pdf(
    res: EvaluationResult,
) -> bytes:
    """
    Generate a minimal free-tier PDF: verdict + key warnings + top 3 recs.
    Uses the same branding but limited to 2 pages.
    """
    report_id = f"HT-FREE-{uuid.uuid4().hex[:8].upper()}"
    gen_ts = datetime.utcnow().strftime("%d %B %Y, %H:%M UTC")

    buf = BytesIO()
    content_frame = Frame(
        2 * cm, 2 * cm,
        PAGE_W - 4 * cm, PAGE_H - 4.5 * cm,
        id="content",
    )
    template = PageTemplate(
        id="content",
        frames=[content_frame],
        onPage=_on_page,
    )
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        title="HomeTruth — Verdict Summary",
        author="HomeTruth Decision OS",
        pageTemplates=[template],
    )

    story: List = []
    story.append(Paragraph("HomeTruth — Verdict Summary", STYLE_TITLE))
    story.append(Spacer(1, 0.5 * cm))

    verdict_color = VERDICT_COLORS.get(res.verdict, BRAND_DARK)
    badge_data = [[_verdict_label(res.verdict)]]
    badge = Table(badge_data, colWidths=[10 * cm], rowHeights=[1.5 * cm])
    badge.setStyle(TableStyle([
        ("BACKGROUND",  (0, 0), (-1, -1), verdict_color),
        ("TEXTCOLOR",   (0, 0), (-1, -1), colors.white),
        ("ALIGN",       (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",      (0, 0), (-1, -1), "MIDDLE"),
        ("FONTSIZE",    (0, 0), (-1, -1), 18),
        ("FONTNAME",    (0, 0), (-1, -1), "Helvetica-Bold"),
    ]))
    story.append(badge)
    story.append(Spacer(1, 0.5 * cm))

    story.append(Paragraph(_safe_str(res.verdict_explanation), STYLE_BODY))
    story.append(Spacer(1, 0.4 * cm))

    # Key metrics
    ls = res.loan_summary or {}
    summary_data = [["Metric", "Value"]]
    summary_data.append(["Total Cost", _inr(res.total_cost)])
    summary_data.append(["Monthly EMI", _inr(ls.get("emi", 0))])
    summary_data.append(["Worst Stress", f"{res.worst_stress_ratio:.0%}"])
    summary_data.append(["Confidence", res.confidence_level])
    story.append(_make_table(summary_data, col_widths=[8.5 * cm, 8.5 * cm]))
    story.append(Spacer(1, 0.5 * cm))

    # Top warnings
    if res.input_quality_warnings:
        story.append(Paragraph("Warnings", STYLE_H2))
        for w in res.input_quality_warnings[:3]:
            story.append(Paragraph(f"• {_safe_str(w)}", STYLE_BODY))
        story.append(Spacer(1, 0.4 * cm))

    # Top 3 recommendations
    if res.recommendations:
        story.append(Paragraph("Top Recommendations", STYLE_H2))
        for r in res.recommendations[:3]:
            story.append(Paragraph(f"• {_safe_str(r)}", STYLE_BODY))
        story.append(Spacer(1, 0.4 * cm))

    story.append(Spacer(1, 1 * cm))
    story.append(
        Paragraph(
            "<b>Want the full report?</b> Get the complete 13-page analysis with "
            "month-by-month cash flow, stress testing, tax benefits, down payment "
            "sensitivity, and a personalised action plan for just ₹999.",
            STYLE_BODY,
        )
    )
    story.append(Spacer(1, 0.5 * cm))
    story.append(
        Paragraph(
            f"<font size=7 color='#64748B'>Report ID: {report_id} | {gen_ts}</font>",
            STYLE_CENTER,
        )
    )

    doc.build(story)
    return buf.getvalue()
