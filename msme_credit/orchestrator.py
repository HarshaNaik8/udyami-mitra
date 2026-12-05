"""Five-agent pipeline (each maps to a Lyzr Agent Studio agent; this class maps to a Manager Agent/SuperFlow).

1 VoiceIntakeAgent  -> profile + consents      2 CashflowAgent -> analysis
3 SchemeMatcherAgent-> cited matches           4 CAMAgent      -> memo
5 SubmissionBridgeAgent -> Cafe packet; submission only through ApprovalGate.
Failure recovery: each step records a status; on failure the case continues in a degraded mode with a human prompt.
"""
from . import cashflow, matcher, risk, cam
from .consent import AuditLog, ConsentRegistry, ApprovalGate, ConsentError


class Case:
    def __init__(self, owner_id, profile):
        self.audit = AuditLog(); self.consents = ConsentRegistry(owner_id, self.audit)
        self.gate = ApprovalGate(owner_id, self.audit)
        self.profile, self.state, self.log = profile, {}, []

    def step(self, name, fn, fallback=None):
        try:
            self.state[name] = fn(); self.log.append((name, "OK"))
        except ConsentError as e:
            self.log.append((name, f"BLOCKED_CONSENT: {e}")); self.state[name] = fallback
        except Exception as e:   # degrade, never guess
            self.log.append((name, f"FAILED: {e}")); self.state[name] = fallback
        return self.state[name]


def run(case: Case, statement_csv: str, rate=18.0, tenure=36):
    p = case.profile
    rows = case.step("statement", lambda: cashflow.parse_statement(statement_csv, case.consents))
    analysis = case.step("analysis", lambda: cashflow.analyse(rows)) if rows else None
    matches = case.step("matches", lambda: matcher.match(p))       # needs no financial data
    if matches: matcher.assert_all_cited(matches)
    if not analysis:
        return {"status": "MATCHES_ONLY", "reason": "no consented statement: scheme list provided, no cashflow or risk view", "matches": matches, "log": case.log}
    d = cashflow.dscr(analysis, p.loan_needed, rate, tenure)
    rk = risk.score(d["dscr"], analysis["inflow_cv"], analysis["months"])
    memo = cam.build_cam(p, analysis, d, rk, matches)
    packet = {"profile": p.__dict__, "analysis": {k: v for k, v in analysis.items() if k != "monthly_inflow"}, "risk": rk["band"]}
    return {"status": "READY_FOR_OWNER_REVIEW", "memo": memo, "packet": packet, "risk": rk, "dscr": d,
            "cafe": cam.cafe_packet("APP-" + case.audit.rows[0]["hash"][:8] if case.audit.rows else "APP-NEW", packet, ["Quotation", "Premises photo"]),
            "log": case.log}
