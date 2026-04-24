# GharSoch - Intelligent Home Buying Decision Platform

GharSoch is a premium financial intelligence platform designed specifically for the Indian real estate market. It provides a data-driven "HomeTruth Verdict" to help buyers decide whether to proceed with a property purchase based on a holistic analysis of their financial profile, loan feasibility, and payment journey.

## 🎯 Core Objective

The platform evaluates a property purchase across six comprehensive steps and provides a definitive verdict:
- ✅ **BUY**: Strong affordability, healthy buffer, and manageable loan exposure.
- ⚠️ **CAUTION**: Financial stress points identified. Proceed with careful planning and risk mitigation.
- ❌ **DO NOT BUY**: High financial risk. The purchase may lead to severe cash flow or liquidity issues.

## 🧠 Advanced Decision Intelligence (100% Feature Set)

GharSoch uses a multi-layered intelligence engine that covers every aspect of the home-buying journey:

### 1. Holistic Property Costing
- **Full Tax Analysis**: GST (5% property, 18% charges), Stamp Duty, and Registration.
- **Hidden Charges**: Maintenance, club house, and other builder-linked outflows.

### 2. Payment Journey & Savings Simulation
- **Dynamic Cash Flow Chart**: Visualizes your liquid savings over the entire payment timeline (Token -> Construction -> Possession).
- **Outflow Tracking**: Identifies "Self-funded" vs "Loan-funded" stress points.

### 3. Indian Tax Benefits (Section 24b & 80C)
- **Net Affordability**: Calculates monthly tax savings from home loan interest (up to ₹2L) and principal (up to ₹1.5L).
- **Real EMI Insight**: Shows how tax deductions effectively reduce your monthly outflow.

### 4. Risk Stress Testing
- **Interest Rate Sensitivity**: Simulates a **+2% interest rate hike** to see if your FOIR (Debt Ratio) stays within safe limits.
- **Retirement Alignment**: Checks if the loan tenure extends beyond the Indian retirement age of 60.

### 5. Liquidity & Buffer Analysis
- **Emergency Preparedness**: Ensures a 6-12 month survival buffer remains *after* all property-related payments.
- **FOIR Analysis**: Strictly monitors that total EMIs do not exceed 40-50% of monthly income.

## 📂 Project Structure

```text
homelet/
├── app/
│   ├── api/v1/             # API Router and Endpoints
│   ├── core/               # App configuration (pydantic-settings)
│   ├── models/schemas/     # Pydantic models for 6-step validation
│   ├── services/           # HomeTruth Decision Engine (Stress Testing + Tax)
│   ├── templates/          # Premium Fintech UI with Chart.js
│   └── main.py             # FastAPI entry point
├── requirements.txt        # Project dependencies
└── README.md               # Project documentation
```

## 🛠️ Technology Stack

- **Backend**: FastAPI (Python)
- **Frontend**: Jinja2, Tailwind CSS, Chart.js
- **Validation**: Pydantic v2
- **Server**: Uvicorn

## 🚀 Getting Started

1. Install dependencies: `pip install -r requirements.txt`
2. Run the application: `python -m uvicorn app.main:app --reload --port 8000`
3. Visit `http://localhost:8000` to start your evaluation.
