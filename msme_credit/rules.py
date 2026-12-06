"""Scheme rule base. EVERY claim the system makes must trace to a Rule with a source.

source_type: OFFICIAL (government document), SECONDARY (bank/news summary of official text),
status: VERIFIED | CONFLICT (sources disagree -> never shown as fact; routed to human/bank to confirm).
Each rule carries the date it was last checked against public sources (`verified_on`, surfaced in every output):
2026-12-06 for the Stand-Up India terms of the 11 November 2026 Cabinet decision, 2026-11-18 for the rest.
Rules must be re-verified before every release.
"""
from dataclasses import dataclass

VERIFIED_ON = "2026-11-18"          # default; a rule checked on another day says so
SUI_CHECKED_ON = "2026-12-06"


@dataclass(frozen=True)
class Rule:
    id: str
    scheme: str
    text: str
    source_url: str
    source_type: str
    status: str = "VERIFIED"
    note: str = ""
    verified_on: str = VERIFIED_ON


_PIB_MUDRA = "https://www.pib.gov.in/PressReleasePage.aspx?PRID=2069170"
_PIB_PMEGP = "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/feb/doc202524496501.pdf"
_SBI_SUI = "https://sbi.co.in/portal/web/sme/sui"
_PMO_SUI = "https://www.pmindia.gov.in/en/news_updates/cabinet-approves-continuation-of-stand-up-india-scheme/"
_CGTMSE = "https://cgtmse.in/Home/VS/101"

RULES = {r.id: r for r in [
    Rule("MUDRA-1", "MUDRA", "Shishu loans up to Rs 50,000; Kishore Rs 50,001 to 5 lakh; Tarun Rs 5 lakh to 10 lakh; Tarun Plus Rs 10 lakh to 20 lakh.", _PIB_MUDRA, "OFFICIAL"),
    Rule("MUDRA-2", "MUDRA", "Tarun Plus (above Rs 10 lakh up to Rs 20 lakh) is for borrowers who have successfully repaid an earlier Tarun loan.", _PIB_MUDRA, "OFFICIAL", note="First-time borrowers are capped at Rs 10 lakh."),
    Rule("MUDRA-3", "MUDRA", "Aimed at non-corporate, non-farm micro and small enterprises (manufacturing, trading, services).", _PIB_MUDRA, "SECONDARY", note="Collateral terms must be confirmed with the lender; no official 'collateral-free at Rs 20 lakh' statement found."),
    Rule("PMEGP-1", "PMEGP", "Maximum project cost for a new unit: Rs 50 lakh (manufacturing), Rs 20 lakh (service).", _PIB_PMEGP, "OFFICIAL"),
    Rule("PMEGP-2", "PMEGP", "Subsidy on project cost, General category: 15% urban, 25% rural; beneficiary contribution 10%.", _PIB_PMEGP, "OFFICIAL"),
    Rule("PMEGP-3", "PMEGP", "Subsidy on project cost, Special category: 25% urban, 35% rural; beneficiary contribution 5%.", _PIB_PMEGP, "OFFICIAL",
         note="Special category includes SC/ST/OBC/minority/women/ex-servicemen/PwD/NER-hill-border (list to be re-checked against current guidelines)."),
    Rule("PMEGP-4", "PMEGP", "Applicant must be 18 or older; PMEGP funds new units (a second loan for upgradation has separate caps).", _PIB_PMEGP, "SECONDARY"),
    Rule("SUI-1", "Stand-Up India", "For women, SC and ST entrepreneurs setting up new (greenfield) enterprises in manufacturing, services, trading or agri-allied activities; scheme continued up to 31.03.2031.", _PMO_SUI, "OFFICIAL", verified_on=SUI_CHECKED_ON),
    Rule("SUI-2", "Stand-Up India", "Composite loan (term loan + working capital) or term loan above Rs 10 lakh and up to Rs 1 crore.", _PMO_SUI, "OFFICIAL", verified_on=SUI_CHECKED_ON),
    Rule("SUI-3", "Stand-Up India", "The loan covers up to 85% of the project cost.", _PMO_SUI, "OFFICIAL",
         note="Confirm your own share of the project cost with the bank branch.", verified_on=SUI_CHECKED_ON),
    Rule("SUI-4", "Stand-Up India", "Credit guarantee coverage of 85% of the loan amount; standard guarantee fee 0.50%.", _PMO_SUI, "OFFICIAL", verified_on=SUI_CHECKED_ON),
    Rule("SUI-5", "Stand-Up India", "Borrower aged 18 or older and not in default to any bank.", _SBI_SUI, "SECONDARY",
         note="Not stated in the 11 November 2026 Cabinet release; confirm with the bank branch."),
    Rule("CGT-1", "CGTMSE", "Collateral-free credit guarantee cover per borrower up to Rs 10 crore from 1 April 2025 (earlier Rs 5 crore). Lender must be a member institution and registers the loan.", _CGTMSE, "SECONDARY"),
    Rule("CGT-2", "CGTMSE", "Guarantee coverage percentage (75-85%, with a higher tier for women/micro loans) differs across sources.", _CGTMSE, "SECONDARY", status="CONFLICT",
         note="Do not state a percentage; ask the lender for the current CGTMSE circular."),
]}


def cite(rule_id: str) -> dict:
    r = RULES[rule_id]
    return {"rule": r.id, "scheme": r.scheme, "source": r.source_url, "type": r.source_type,
            "status": r.status, "verified_on": r.verified_on, "note": r.note}
