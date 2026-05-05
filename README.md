# GharSoch / HomeTruth - Intelligent Home Buying Decision Platform

GharSoch is a financial intelligence platform for the Indian real estate market. It generates a data-driven **HomeTruth Verdict** to help buyers decide whether to proceed with a purchase by analyzing true property cost, cash-flow impact across the payment journey, and loan risk.

## 🎯 Core Objective

The platform produces a definitive verdict:
- ✅ **BUY**: Strong affordability and manageable risk profile.
- ⚠️ **CAUTION**: Stress points identified; proceed with risk mitigation.
- ❌ **DO NOT BUY**: High financial risk and potential liquidity issues.

## 🧠 Decision Intelligence (Implemented)

### 1. True Total Cost Breakdown
- Base property price
- GST on property price (default 5%)
- Other charges (maintenance/parking/etc.) with GST (default 18%)
- Stamp duty (default 6%) + registration fee

### 2. Payment Journey Simulation (Self vs Loan)
- Configurable payment steps with timing (in months)
- Splits outflows by **Self** vs **Loan**
- Produces a cash-flow series (savings over time) for charts

### 3. Loan Affordability + FOIR
- Computes EMI on the loan-funded portion of the payment journey
- Calculates FOIR using total EMIs (new EMI + existing EMIs) vs total monthly income

### 4. Stress Testing (+2% Interest Rate)
- Simulates EMI and FOIR under a +2% interest-rate scenario

### 5. Tax Benefit Estimate (India: Section 24b & 80C)
- Estimates first-year interest and principal deductions (caps applied)
- Converts to a monthly tax-savings estimate (assumes 30% tax bracket)

### 6. Retirement Alignment (Age 60)
- Flags risk if loan tenure extends beyond retirement age assumptions

## 🔌 API

- **POST** `/api/v1/evaluate`
- **Request/Response**: Pydantic models under `app/models/schemas/evaluation.py`

## 📂 Project Structure

```text
homeTruth/
├── app/
│   ├── api/v1/
│   │   ├── endpoints/
│   │   │   └── evaluation.py        # POST /api/v1/evaluate
│   │   └── api.py                   # Router wiring
│   ├── core/
│   │   └── config.py                # App settings
│   ├── models/schemas/
│   │   └── evaluation.py            # Request/response schemas
│   ├── services/
│   │   └── evaluator.py             # Evaluation engine
│   ├── templates/                   # UI (Jinja2)
│   └── main.py                      # FastAPI entry point
├── requirements.txt
└── README.md
```

## 🛠️ Technology Stack

- **Backend**: FastAPI (Python)
- **Frontend**: Jinja2 templates, Tailwind CSS, Chart.js (via templates)
- **Validation**: Pydantic
- **Server**: Uvicorn

## 🚀 Getting Started

1. Install dependencies: `pip install -r requirements.txt`
2. Run the app (from this folder): `python -m uvicorn app.main:app --reload --port 8000`
3. Open `http://localhost:8000` (UI) or call `POST http://localhost:8000/api/v1/evaluate`
