"""UPI / bank-statement cashflow engine. Needs `upi_statement` consent. Money in integer rupees."""
import csv, io, statistics
from collections import defaultdict

NON_BUSINESS = ("loan", "emi", "refund", "reversal", "self", "own account", "interest", "salary")


def parse_statement(csv_text: str, consents=None):
    """CSV columns: date(YYYY-MM-DD), description, amount, type(CR|DR)."""
    if consents is not None:
        consents.require("upi_statement")
    rows = []
    for r in csv.DictReader(io.StringIO(csv_text)):
        rows.append({"date": r["date"].strip(), "desc": r["description"].strip().lower(),
                     "amount": int(round(float(r["amount"]))), "type": r["type"].strip().upper()})
    return rows


def emi(principal, annual_rate_pct, months):
    r = annual_rate_pct / 1200
    if r == 0: return principal / months
    return principal * r * (1 + r) ** months / ((1 + r) ** months - 1)


def analyse(rows, margin_pct=25, existing_obligation_monthly=0):
    """Verified monthly business inflow, seasonality (CV), and debt-service capacity.
    margin_pct is an owner-declared (or sector-default) operating margin on inflow: stated, not hidden."""
    monthly, excluded = defaultdict(int), 0
    for t in rows:
        if t["type"] != "CR": continue
        if any(k in t["desc"] for k in NON_BUSINESS):
            excluded += t["amount"]; continue
        monthly[t["date"][:7]] += t["amount"]
    months = sorted(monthly)
    vals = [monthly[m] for m in months]
    avg = statistics.mean(vals) if vals else 0
    cv = (statistics.pstdev(vals) / avg) if avg else 0
    surplus = avg * margin_pct / 100 - existing_obligation_monthly
    return {"months": len(months), "monthly_inflow": {m: monthly[m] for m in months},
            "avg_monthly_inflow": round(avg), "inflow_cv": round(cv, 3),
            "excluded_non_business_credits": excluded, "monthly_surplus": round(surplus),
            "margin_pct_assumed": margin_pct}


def dscr(analysis, loan_amount, annual_rate_pct, tenure_months):
    e = emi(loan_amount, annual_rate_pct, tenure_months)
    return {"emi": round(e), "dscr": round(analysis["monthly_surplus"] / e, 2) if e else None}
