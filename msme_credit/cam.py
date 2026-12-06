"""Explainable Credit Appraisal Memo + JanAI Cafe submission bridge packet."""
import hashlib, json, base64
from .consent import packet_hash
from .matcher import rupees

DOC_CHECKLIST = ["Udyam registration (if any)", "Identity proof (verified at Cafe, number not stored)",
                 "Address proof", "12-month UPI/bank statement (consented export)", "Quotation for assets/stock",
                 "Photo of business premises", "Existing-loan statement (if any)"]


def build_cam(profile, analysis, dscr_info, risk, matches, fairness_note="Gender/region are not model inputs; audit results in appendix."):
    L = ["# Credit Appraisal Memo (AI-prepared draft)",
         "> Prepared for branch-officer review. Not a credit decision. Eligibility claims cite sources and show `verified_on`.", "",
         "## Applicant (minimised)", f"- Sector: {profile.sector}; location: {profile.location}; greenfield: {profile.greenfield}",
         f"- Requested: Rs {rupees(profile.loan_needed)}", "", "## Verified cashflow (consented)",
         f"- Months analysed: {analysis['months']}; average monthly business inflow: Rs {rupees(analysis['avg_monthly_inflow'])}",
         f"- Inflow variation (CV): {analysis['inflow_cv']}; non-business credits excluded: Rs {rupees(analysis['excluded_non_business_credits'])}",
         f"- Assumed operating margin: {analysis['margin_pct_assumed']}% (owner-declared/sector default)",
         f"- Indicative EMI: Rs {rupees(dscr_info['emi'])}; debt-service cover: {dscr_info['dscr']}", "",
         "## Risk view (explainable)", f"- Band: **{risk['band']}**" + (f", PD estimate {risk['pd']}" if risk['pd'] is not None else "")]
    L += [f"  - {r}" for r in risk["reasons"]]
    L += ["", "## Scheme options with citations"]
    for m in matches:
        L.append(f"### {m['scheme']}: {m['verdict']}")
        for c in m["claims"]:
            for ct in c.cites:
                flag = " **[SOURCES CONFLICT: confirm]**" if ct["status"] == "CONFLICT" else ""
                L.append(f"- {c.text} [{ct['rule']}]({ct['source']}) ({ct['type']}, verified {ct['verified_on']}){flag}")
    L += ["", "## Fairness", f"- {fairness_note}", "", "## Document checklist"] + [f"- [ ] {d}" for d in DOC_CHECKLIST]
    return "\n".join(L)


def cafe_packet(application_id: str, packet: dict, missing_docs: list):
    """QR payload carries only an id + hash + the list of steps for the operator; no PII, no statement data."""
    h = packet_hash(packet)
    payload = {"app": application_id, "hash": h[:16], "steps": ["biometric e-KYC (SIMULATED)", "document attestation", "portal upload (SIMULATED)"],
               "missing_docs": missing_docs}
    return {"payload": payload, "qr_text": base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode(),
            "operator_can_approve": False}
