"""Citation-grounded scheme matcher. No claim can be emitted without a rule citation (zero-hallucination guard).
Conflicting rules are never stated as fact: verdict becomes CHECK_WITH_BANK with the conflict note."""
import re
from dataclasses import dataclass
from .rules import RULES, cite

SPECIAL = {"SC", "ST", "OBC", "MINORITY", "EX_SERVICEMAN", "PWD"}   # PMEGP-3 (to be re-checked)


@dataclass
class Profile:
    """Data-minimised: only fields needed for eligibility. No Aadhaar, no bank numbers."""
    age: int
    gender: str                 # asked, never inferred; used for eligibility rules and fairness audit only
    category: str               # SC | ST | OBC | MINORITY | GENERAL ...
    sector: str                 # manufacturing | service | trading | agri_allied
    greenfield: bool
    location: str               # rural | urban
    loan_needed: int            # rupees
    prior_tarun_repaid: bool = False
    in_default: bool = False
    entity: str = "individual"  # individual | proprietorship | shg | company


@dataclass
class Claim:
    text: str
    cites: list


def _c(text, *rule_ids):
    if not rule_ids: raise ValueError("claim without citation is not allowed")
    return Claim(text, [cite(r) for r in rule_ids])


def rupees(n: int) -> str:
    """Indian grouping: 5000000 -> "50,00,000"."""
    head, tail = str(n)[:-3], str(n)[-3:]
    return re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail if head else tail


def match(p: Profile):
    out = []
    # ---- MUDRA
    cl = []
    if p.entity == "company":
        out.append({"scheme": "MUDRA", "verdict": "NOT_ELIGIBLE", "claims": [_c("MUDRA targets non-corporate enterprises.", "MUDRA-3")]})
    else:
        if p.loan_needed <= 50_000: tier = "Shishu"
        elif p.loan_needed <= 500_000: tier = "Kishore"
        elif p.loan_needed <= 1_000_000: tier = "Tarun"
        elif p.loan_needed <= 2_000_000: tier = "Tarun Plus"
        else: tier = None
        if tier is None:
            out.append({"scheme": "MUDRA", "verdict": "NOT_ELIGIBLE", "claims": [_c("Amount exceeds the Rs 20 lakh MUDRA ceiling.", "MUDRA-1")]})
        elif tier == "Tarun Plus" and not p.prior_tarun_repaid:
            out.append({"scheme": "MUDRA", "verdict": "NOT_ELIGIBLE", "claims": [
                _c("Amount falls in Tarun Plus, which needs a repaid earlier Tarun loan; a first-time borrower is capped at Rs 10 lakh.", "MUDRA-1", "MUDRA-2")]})
        else:
            out.append({"scheme": "MUDRA", "verdict": "ELIGIBLE", "tier": tier, "claims": [
                _c(f"Requested amount falls in the {tier} tier.", "MUDRA-1"),
                _c("Collateral terms: confirm with the lender (no official statement found).", "MUDRA-3")]})
    # ---- PMEGP
    cap = 5_000_000 if p.sector == "manufacturing" else 2_000_000
    if p.age < 18 or not p.greenfield:
        out.append({"scheme": "PMEGP", "verdict": "NOT_ELIGIBLE", "claims": [_c("PMEGP needs age 18+ and funds new units.", "PMEGP-4")]})
    elif p.sector not in ("manufacturing", "service"):
        out.append({"scheme": "PMEGP", "verdict": "CHECK_WITH_BANK", "claims": [_c("Project-cost caps are defined for manufacturing and service units; confirm your activity category with the District Industries Centre.", "PMEGP-1")]})
    else:
        special = p.gender.upper() == "FEMALE" or p.category.upper() in SPECIAL
        rate = (35 if p.location == "rural" else 25) if special else (25 if p.location == "rural" else 15)
        eligible_cost = min(p.loan_needed, cap)
        subsidy = eligible_cost * rate // 100
        out.append({"scheme": "PMEGP", "verdict": "ELIGIBLE", "subsidy_estimate": subsidy, "subsidy_rate_pct": rate, "claims": [
            _c(f"Project cost cap for {p.sector}: Rs {rupees(cap)}.", "PMEGP-1"),
            _c(f"{'Special' if special else 'General'} category, {p.location}: subsidy {rate}% (Rs {rupees(subsidy)}, margin money; an estimate assuming the project cost is about the loan amount).", "PMEGP-3" if special else "PMEGP-2")]})
    # ---- Stand-Up India
    sui_ok = (p.gender.upper() == "FEMALE" or p.category.upper() in {"SC", "ST"}) and p.greenfield and p.age >= 18 and not p.in_default
    if not sui_ok:
        out.append({"scheme": "Stand-Up India", "verdict": "NOT_ELIGIBLE", "claims": [_c("Needs a woman or SC/ST borrower, 18+, a new (greenfield) enterprise and no bank default.", "SUI-1", "SUI-5")]})
    elif not (1_000_000 < p.loan_needed <= 10_000_000):
        out.append({"scheme": "Stand-Up India", "verdict": "NOT_ELIGIBLE", "claims": [_c("Loan must be above Rs 10 lakh and up to Rs 1 crore.", "SUI-2")]})
    else:
        out.append({"scheme": "Stand-Up India", "verdict": "ELIGIBLE", "claims": [
            _c("Profile fits eligibility and loan-size band.", "SUI-1", "SUI-2", "SUI-5"),
            _c("The loan covers up to 85% of project cost; confirm your own share with the branch.", "SUI-3"),
            _c("Credit guarantee covers 85% of the loan; standard guarantee fee 0.50%.", "SUI-4")]})
    # ---- CGTMSE (guarantee for the lender, not a loan)
    out.append({"scheme": "CGTMSE", "verdict": "CHECK_WITH_BANK" if p.loan_needed <= 100_000_000 else "NOT_ELIGIBLE", "claims": [
        _c("Collateral-free guarantee up to Rs 10 crore: ask the lender to cover your loan.", "CGT-1"),
        _c("Coverage percentage is reported inconsistently; the lender confirms.", "CGT-2")]})
    return out


def assert_all_cited(matches):
    for m in matches:
        for c in m["claims"]:
            if not c.cites: raise AssertionError("uncited claim")
            for ct in c.cites:
                if ct["rule"] not in RULES: raise AssertionError("unknown rule")
    return True
