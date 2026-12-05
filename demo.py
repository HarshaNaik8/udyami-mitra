"""End-to-end demo: python3 demo.py  (all data synthetic; submission/bank/e-KYC steps SIMULATED)"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests"))
from msme_credit import orchestrator, risk
from msme_credit.matcher import Profile
from test_msme import CSV

p = Profile(age=34, gender="FEMALE", category="OBC", sector="manufacturing", greenfield=False, location="rural", loan_needed=500_000)
case = orchestrator.Case("demo-owner", p)
print("== Run WITHOUT consent ==");  print(orchestrator.run(orchestrator.Case("x", p), CSV)["status"])
case.consents.grant("upi_statement", "scheme matching"); case.consents.grant("share_with_lender", "apply to bank")
r = orchestrator.run(case, CSV)
print("== Run WITH consent ==", r["status"]); print(r["memo"])
case.gate.owner_approves(r["packet"], "owner:demo-owner", otp_ok=True)
print("== Submit ==", case.gate.submit(r["packet"], "bank-branch", case.consents))
print("audit chain valid:", case.audit.verify())
rows = risk.evaluate(risk.synthetic_population(4000))
print("== Benchmarks (SYNTHETIC) ==")
print("brier:", risk.brier(rows)); print("calibration:", risk.calibration_bins(rows))
for a in ("gender", "region"): print(json.dumps(risk.fairness_audit(rows, a)))
