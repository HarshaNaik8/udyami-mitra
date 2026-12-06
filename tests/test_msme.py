import unittest, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from msme_credit import rules, matcher, cashflow, risk, intake, cam, orchestrator
from msme_credit.consent import AuditLog, ConsentRegistry, ApprovalGate, ConsentError
from msme_credit.matcher import Profile

CSV = "date,description,amount,type\n" + "\n".join(
    f"2026-{m:02d}-{d:02d},UPI from customer {d},{a},CR" for m in range(1, 7) for d, a in ((3, 30000), (15, 25000), (25, 20000))
) + "\n2026-03-05,LOAN disbursal,200000,CR\n2026-04-01,refund order,5000,CR\n2026-04-02,rent,8000,DR\n"


def prof(**kw):
    base = dict(age=32, gender="FEMALE", category="OBC", sector="manufacturing", greenfield=True, location="rural", loan_needed=800_000)
    base.update(kw); return Profile(**base)


class Matcher(unittest.TestCase):
    def test_all_claims_cited(self):
        self.assertTrue(matcher.assert_all_cited(matcher.match(prof())))

    def test_uncited_claim_rejected(self):
        with self.assertRaises(ValueError): matcher._c("trust me")

    def test_pmegp_special_rural(self):
        m = {x["scheme"]: x for x in matcher.match(prof())}
        self.assertEqual(m["PMEGP"]["subsidy_rate_pct"], 35); self.assertEqual(m["PMEGP"]["subsidy_estimate"], 280_000)

    def test_pmegp_cap_applies(self):
        m = {x["scheme"]: x for x in matcher.match(prof(sector="service", loan_needed=3_000_000))}
        self.assertEqual(m["PMEGP"]["subsidy_estimate"], 2_000_000 * 35 // 100)

    def test_mudra_tarun_plus_needs_history(self):
        m = {x["scheme"]: x for x in matcher.match(prof(loan_needed=1_500_000))}
        self.assertEqual(m["MUDRA"]["verdict"], "NOT_ELIGIBLE")
        m = {x["scheme"]: x for x in matcher.match(prof(loan_needed=1_500_000, prior_tarun_repaid=True))}
        self.assertEqual(m["MUDRA"]["tier"], "Tarun Plus")

    def test_conflicts_never_stated_as_fact(self):
        m = {x["scheme"]: x for x in matcher.match(prof(loan_needed=2_000_000))}
        self.assertEqual(m["CGTMSE"]["verdict"], "CHECK_WITH_BANK")
        flags = [ct["status"] for c in m["CGTMSE"]["claims"] for ct in c.cites]
        self.assertIn("CONFLICT", flags)
        for c in m["CGTMSE"]["claims"]:
            self.assertNotRegex(c.text, r"\d+%")

    def test_sui_not_for_general_male(self):
        m = {x["scheme"]: x for x in matcher.match(prof(gender="MALE", category="GENERAL"))}
        self.assertEqual(m["Stand-Up India"]["verdict"], "NOT_ELIGIBLE")


class StandUpIndia(unittest.TestCase):
    URL = "https://www.pmindia.gov.in/en/news_updates/cabinet-approves-continuation-of-stand-up-india-scheme/"

    def sui(self, **kw):
        return {x["scheme"]: x for x in matcher.match(prof(**kw))}["Stand-Up India"]

    def test_loan_band_is_above_ten_lakh_up_to_one_crore(self):
        for loan, verdict in ((1_000_000, "NOT_ELIGIBLE"), (1_000_001, "ELIGIBLE"), (10_000_000, "ELIGIBLE"),
                              (10_000_001, "NOT_ELIGIBLE")):
            self.assertEqual(self.sui(loan_needed=loan)["verdict"], verdict, loan)

    def test_no_conflict_and_borrower_share_is_left_to_the_branch(self):
        claims = self.sui(loan_needed=2_000_000)["claims"]
        cites = {c["rule"]: c for claim in claims for c in claim.cites}
        self.assertEqual(set(cites), {"SUI-1", "SUI-2", "SUI-3", "SUI-4", "SUI-5"})
        self.assertEqual({c["status"] for c in cites.values()}, {"VERIFIED"})
        said = " ".join(c.text for c in claims)
        for words in ("up to 85% of project cost", "your own share", "85% of the loan", "0.50%"):
            self.assertIn(words, said)
        self.assertNotRegex(said, r"inconsistent|disagree")

    def test_official_source_and_per_rule_date(self):
        for rule_id in ("SUI-1", "SUI-2", "SUI-3", "SUI-4"):
            cite = rules.cite(rule_id)
            self.assertEqual((cite["source"], cite["type"], cite["status"], cite["verified_on"]),
                             (self.URL, "OFFICIAL", "VERIFIED", "2026-12-06"), rule_id)
        # age and default are not in the Cabinet release: they keep their own source and date
        cite = rules.cite("SUI-5")
        self.assertEqual((cite["type"], cite["verified_on"]), ("SECONDARY", "2026-11-18"))
        for rule_id in ("MUDRA-1", "PMEGP-1", "CGT-1", "CGT-2"):
            self.assertEqual(rules.cite(rule_id)["verified_on"], "2026-11-18")

    def test_the_guarantee_is_not_mixed_into_cgtmse(self):
        m = {x["scheme"]: x for x in matcher.match(prof(loan_needed=2_000_000))}
        self.assertEqual({c["rule"] for claim in m["CGTMSE"]["claims"] for c in claim.cites}, {"CGT-1", "CGT-2"})


class ClaimTexts(unittest.TestCase):
    def test_indian_grouping(self):
        m = {x["scheme"]: x for x in matcher.match(prof(loan_needed=800_000))}
        said = " ".join(c.text for c in m["PMEGP"]["claims"])
        self.assertIn("Rs 50,00,000", said)
        self.assertIn("Rs 2,80,000", said)

    def test_subsidy_says_what_it_assumes(self):
        m = {x["scheme"]: x for x in matcher.match(prof())}
        self.assertIn("estimate assuming the project cost is about the loan amount", m["PMEGP"]["claims"][1].text)


class Cashflow(unittest.TestCase):
    def setUp(self):
        self.audit = AuditLog(); self.c = ConsentRegistry("o1", self.audit)

    def test_needs_consent(self):
        with self.assertRaises(ConsentError): cashflow.parse_statement(CSV, self.c)

    def test_excludes_loans_and_refunds(self):
        self.c.grant("upi_statement", "scheme matching")
        a = cashflow.analyse(cashflow.parse_statement(CSV, self.c))
        self.assertEqual(a["months"], 6); self.assertEqual(a["avg_monthly_inflow"], 75000)
        self.assertEqual(a["excluded_non_business_credits"], 205000)

    def test_consent_expiry_and_revoke(self):
        self.c.grant("upi_statement", "x", ttl_s=10, now=1000)
        with self.assertRaises(ConsentError): self.c.require("upi_statement", now=2000)
        self.c.grant("upi_statement", "x"); self.c.revoke("upi_statement")
        with self.assertRaises(ConsentError): self.c.require("upi_statement")

    def test_emi(self):
        self.assertAlmostEqual(cashflow.emi(100000, 12, 12), 8884.88, places=1)


class Approval(unittest.TestCase):
    def setUp(self):
        self.audit = AuditLog(); self.c = ConsentRegistry("o1", self.audit); self.g = ApprovalGate("o1", self.audit)
        self.packet = {"loan": 500000}; self.c.grant("share_with_lender", "apply")

    def test_unapproved_blocked(self):
        with self.assertRaises(PermissionError): self.g.submit(self.packet, "bank", self.c)

    def test_agent_and_cafe_cannot_approve(self):
        for who in ("agent:cam", "cafe:op1"):
            with self.assertRaises(PermissionError): self.g.owner_approves(self.packet, who, True)

    def test_otp_required(self):
        with self.assertRaises(PermissionError): self.g.owner_approves(self.packet, "owner:o1", False)

    def test_tamper_after_approval_blocked(self):
        self.g.owner_approves(self.packet, "owner:o1", True)
        self.assertEqual(self.g.submit(self.packet, "bank", self.c)["status"], "SUBMITTED_SIMULATED")
        with self.assertRaises(PermissionError): self.g.submit({"loan": 900000}, "bank", self.c)

    def test_submit_needs_share_consent(self):
        self.g.owner_approves(self.packet, "owner:o1", True); self.c.revoke("share_with_lender")
        with self.assertRaises(ConsentError): self.g.submit(self.packet, "bank", self.c)

    def test_audit_chain(self):
        self.g.owner_approves(self.packet, "owner:o1", True)
        self.assertTrue(self.audit.verify()); self.audit.rows[0]["actor"] = "x"; self.assertFalse(self.audit.verify())


class Risk(unittest.TestCase):
    def test_thin_file_not_penalised(self):
        r = risk.score(1.5, 0.2, 2); self.assertEqual(r["band"], "NEEDS_MORE_DATA"); self.assertIsNone(r["pd"])

    def test_bands_and_reasons(self):
        r = risk.score(1.6, 0.2, 12); self.assertEqual(r["band"], "LOW"); self.assertTrue(r["reasons"])
        self.assertEqual(risk.score(0.7, 0.8, 6)["band"], "HIGH_REFER")

    def test_audit_catches_and_mitigates(self):
        rows = risk.evaluate(risk.synthetic_population(4000))
        fg = risk.fairness_audit(rows, "gender")
        self.assertIn("F", fg["thin_file_share"])
        self.assertGreater(fg["thin_file_share"]["F"], fg["thin_file_share"]["M"])   # thin-file burden surfaced
        self.assertTrue(fg["passes_four_fifths"])
        self.assertLess(risk.brier(rows), 0.2)
        for b in risk.calibration_bins(rows): self.assertLess(abs(b["mean_pd"] - b["observed"]), 0.08)


class Intake(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(intake.parse_amount("5 lakh"), 500000); self.assertEqual(intake.parse_amount("೨.೫ ಲಕ್ಷ"), 250000)
        self.assertEqual(intake.parse_amount("50 hazaar"), 50000); self.assertEqual(intake.parse_amount("१० लाख"), 1000000)

    def test_yes_no(self):
        self.assertTrue(intake.parse_yes_no("haudu")); self.assertFalse(intake.parse_yes_no("illa")); self.assertIsNone(intake.parse_yes_no("hmm"))

    def test_questions_all_langs(self):
        for q in intake.QUESTIONS.values(): self.assertEqual(set(q), {"en", "hi", "kn", "ta", "te"})


class EndToEnd(unittest.TestCase):
    def test_without_consent_degrades(self):
        case = orchestrator.Case("o1", prof())
        r = orchestrator.run(case, CSV)
        self.assertEqual(r["status"], "MATCHES_ONLY")

    def test_full(self):
        case = orchestrator.Case("o1", prof(loan_needed=500_000))
        case.consents.grant("upi_statement", "scheme matching")
        r = orchestrator.run(case, CSV)
        self.assertEqual(r["status"], "READY_FOR_OWNER_REVIEW")
        self.assertIn("SOURCES CONFLICT", r["memo"]); self.assertIn("Not a credit decision", r["memo"])
        self.assertFalse(r["cafe"]["operator_can_approve"])
        self.assertNotIn("Aadhaar", str(r["packet"]))


if __name__ == "__main__":
    unittest.main()
