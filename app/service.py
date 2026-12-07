"""Case service: the only way the outer layers touch a case.

Numbers, eligibility and scores come from msme_credit. Financial data is used only while consented, only the owner
approves, approval is bound to the exact packet hash, and bank / SMS / café integrations are SIMULATED.
Agents are called only with `ai_processing` consent and never while the store lock is held.
"""
import base64
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date

from msme_credit import cam, cashflow, matcher, risk
from msme_credit.consent import SCOPES, ApprovalGate, ConsentError, packet_hash as hash_packet
from msme_credit.intake import is_unsure

from . import dialog
from .agents import NOT_SENT, AgentHub

INTAKE, PROFILE_READY, REVIEWED = "INTAKE", "PROFILE_READY", "REVIEWED"
APPROVED, SUBMITTED = "APPROVED", "SUBMITTED_SIMULATED"

RATE_PCT, TENURE_MONTHS = 18.0, 36
MAX_ROWS, MAX_AMOUNT, MAX_TEXT = 20_000, 1e12, 2_000
COLUMNS = ("date", "description", "amount", "type")
CONSENT_TTL_S = 24 * 3600
OTP_TTL_S, OTP_ATTEMPTS = 300, 5
OTP_WINDOW_S, OTP_ISSUES_PER_WINDOW, OTP_FAILURES_PER_WINDOW = 3600, 5, 10
TICKET_TTL_S = 24 * 3600
CODE_ALPHABET, CODE_LENGTH = "ABCDEFGHJKMNPQRSTUVWXYZ23456789", 8      # no 0/O, 1/I/L
CAFE_STEPS = ("ekyc", "attest_documents", "portal_upload")
CHANNEL = "SIMULATED_BANK_PORTAL"
PROTECTED = ("gender", "category")                                    # kept out of the packet profile
TRACE = ("agent", "source", "reason")

PURPOSES = {
    "upi_statement": "analyse business cashflow from the uploaded statement",
    "identity_docs": "check identity documents",
    "business_profile": "use the business profile to match schemes",
    "share_with_lender": "send the approved application to the lender",
    "cafe_assist": "let a JanAI Cafe operator assist with the application",
    "ai_processing": "use AI agents to understand answers and explain results",
}


class ServiceError(Exception):
    """`code`: not_found | forbidden | bad_request | conflict | consent_required."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()   # any str from JSON


def _check_statement(text):
    """Reject anything parse_statement would crash on or silently misread. Messages never quote file contents."""
    def bad(why):
        raise ServiceError("bad_request", why)

    if not isinstance(text, str):
        bad("statement must be CSV text")
    reader = csv.reader(io.StringIO(text), strict=True)
    try:
        header = next(reader, [])
        if not set(COLUMNS) <= set(header):
            bad("statement needs the columns date, description, amount, type")
        count = 0
        for values in reader:
            if not values:
                continue
            count += 1
            if count > MAX_ROWS:
                bad(f"statement has more than {MAX_ROWS} rows")
            if len(values) != len(header):
                bad(f"row {count}: wrong number of fields")
            row = dict(zip(header, values))
            day = row["date"].strip()
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day, re.ASCII):
                    raise ValueError
                date.fromisoformat(day)
            except ValueError:
                bad(f"row {count}: date must be a real YYYY-MM-DD date")
            try:
                amount = float(row["amount"])
            except ValueError:
                amount = None
            if amount is None or not 0 <= amount <= MAX_AMOUNT:        # also rejects nan and inf
                bad(f"row {count}: amount must be a non-negative number")
            if row["type"].strip().upper() not in ("CR", "DR"):
                bad(f"row {count}: type must be CR or DR")
    except csv.Error:
        bad("statement is not valid CSV")
    if not count:
        bad("statement has no transactions")


def _labelled(state, reply) -> dict:
    """Mark `reply` while the value waiting for the owner's yes is an AI proposal, so it stays labelled after a
    retry or a reload."""
    return {**reply, "proposed_by": "ai"} if (state["pending"] or {}).get("proposed_by") else reply


class CaseService:
    def __init__(self, store, clock=time.time, demo_mode=True, agents=None):
        self.store, self.clock, self.demo_mode = store, clock, demo_mode
        self.agents = agents or AgentHub()                    # no key: local templates only

    # ---- helpers (call inside self._tx())

    @contextmanager
    def _tx(self):
        with self.store.transaction(commit_on=(ServiceError,)):
            yield

    def _audit(self, case_id):
        return self.store.audit(case_id, self.clock)

    def _consents(self, case_id):
        return self.store.consents(case_id, self.clock)

    def _require(self, case_id, scope):
        """The live grant, or consent_required."""
        try:
            return self._consents(case_id).require(scope)
        except ConsentError as e:
            raise ServiceError("consent_required", str(e)) from None

    def _check_id(self, case_id):
        if not isinstance(case_id, str) or not re.fullmatch(r"[0-9a-f]{32}", case_id):
            raise ServiceError("not_found", "no such case")

    def _find(self, case_id):
        self._check_id(case_id)
        case = self.store.get_case(case_id)
        if case is None:
            raise ServiceError("not_found", "no such case")
        return case

    def _load(self, case_id):
        """The case, after dropping whatever a lapsed consent no longer covers."""
        case = self._find(case_id)
        if case["analysis"] is not None and not self._consents(case_id).active("upi_statement"):
            self._drop_financial(case, "system", "consent_expired")
        if (case["status"] != SUBMITTED and self.store.get_approval(case_id)      # a submitted record is kept
                and not self._consents(case_id).active("share_with_lender")):
            self._void_approval(case, "system", "consent_expired")
        return case

    def _mutable(self, case):
        if case["status"] == SUBMITTED:
            raise ServiceError("conflict", "the application is already submitted")

    def _invalidate(self, case, actor, reason):
        """Something the review was built from changed: the review, OTP and approval no longer stand."""
        case["review"] = None
        self._void_approval(case, actor, reason)

    def _void_approval(self, case, actor, reason):
        """Drop the approval and any live OTP. A submitted application keeps its status."""
        case_id = case["case_id"]
        approved = self.store.get_approval(case_id)
        self.store.delete_approval(case_id)
        self.store.delete_otp(case_id)
        if case["status"] != SUBMITTED:
            if case["review"] is not None:
                case["status"] = REVIEWED
            else:
                case["status"] = PROFILE_READY if case["state"]["done"] else INTAKE
            if approved:
                self._audit(case_id).add(actor, "APPROVAL_VOIDED", {"reason": reason})
        self.store.save_case(case)

    def _drop_financial(self, case, actor, reason):
        if case["analysis"] is None and case["review"] is None:
            return
        if case["analysis"] is not None and case["status"] != SUBMITTED:
            case["cafe_steps"] = 0
        case["analysis"] = None
        self._invalidate(case, actor, reason)
        self.store.delete_financial_idempotency(case["case_id"])
        self._audit(case["case_id"]).add(actor, "STATEMENT_DATA_DELETED", {"reason": reason})

    def _apply_state(self, case, state, field):
        before = case["state"]
        if state == before:
            return
        case["state"] = state
        owner = f"owner:{case['case_id']}"
        stored = state["answers"] != before["answers"]
        detail = {"field": field, "stored": stored}
        if (state["pending"] or (stored and before["pending"]) or {}).get("proposed_by"):
            detail["proposed_by"] = "ai"                      # proposed, or confirmed by this turn
        self._audit(case["case_id"]).add(owner, "DIALOG_UPDATED", detail)
        if stored:
            case["cafe_steps"] = 0                            # the operator assisted with different answers
        if stored or state["done"] != before["done"]:
            self._invalidate(case, owner, "answers_changed")
        else:
            self.store.save_case(case)

    def _refuse_otp(self, case_id, why):
        self._audit(case_id).add("system", "OTP_REJECTED", {"reason": why})
        raise ServiceError("forbidden", why)

    def _limit_otp(self, case_id, kind, limit, why):
        """Refuse once `limit` events of this kind fall inside the rolling window."""
        if self.store.count_otp_events(case_id, kind, self.clock() - OTP_WINDOW_S) >= limit:
            self._refuse_otp(case_id, why)

    def _limit_failures(self, case_id):
        self._limit_otp(case_id, "failure", OTP_FAILURES_PER_WINDOW, "too many wrong codes: try again later")

    # ---- intake

    def create_case(self, lang) -> dict:
        try:
            state = dialog.new_state(lang)
        except ValueError as e:
            raise ServiceError("bad_request", str(e)) from None
        case_id = secrets.token_hex(16)
        with self._tx():
            self.store.insert_case(case_id, "APP-" + secrets.token_hex(4).upper(), state, INTAKE)
            self._audit(case_id).add(f"owner:{case_id}", "CASE_CREATED", {"lang": lang})
        return {"case_id": case_id, "prompt": dialog.prompt(state)}

    def set_language(self, case_id, lang) -> dict:
        """Change the language of the conversation. Answers, review and approval are unaffected."""
        if lang not in dialog.LANGS:
            raise ServiceError("bad_request", "unsupported language")
        with self._tx():
            case = self._load(case_id)
            if case["state"]["lang"] != lang:
                case["state"] = {**case["state"], "lang": lang}
                self.store.save_case(case)
        return self.get_case(case_id)

    def dialog_turn(self, case_id, text) -> dict:
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ServiceError("bad_request", f"text must be a string of at most {MAX_TEXT} characters")
        with self._tx():
            case = self._load(case_id)
            self._mutable(case)
            field = dialog.current_field(case["state"])
            state, reply = dialog.turn(case["state"], text)
            self._apply_state(case, state, field)
        if reply["type"] == "retry":
            return _labelled(state, self._extract(case_id, case["state"], text, reply))
        return _labelled(state, reply)

    def _extract(self, case_id, state, text, reply):
        """Ask the intake agent about an utterance the rules could not read. The value still needs the owner's yes.

        Deliberate refusals stand: a pending read-back, "I don't know", and digits the rules rejected.
        """
        field = dialog.current_field(state)
        if state["pending"] or is_unsure(text) or (dialog.FIELDS[field] in ("amount", "number")
                                                   and re.search(r"\d", text)):
            return reply
        if not self._ai_allowed(case_id):
            return reply
        out = self.agents.extract(field, text, state["lang"], use_llm=True)
        self._audit_ai(case_id, out)
        value = out["value"]
        if value is None:
            return reply
        with self._tx():
            case = self._load(case_id)
            if case["state"] != state or case["status"] == SUBMITTED or not self._consents(case_id).active("ai_processing"):
                return reply                                  # overtaken while the agent was answering
            try:
                pending = dialog.set_answer(state, field, value)
            except ValueError:
                return reply
            pending["pending"]["proposed_by"] = "ai"
            self._apply_state(case, pending, field)
        shown = dialog.prompt(pending)
        return {"type": "readback", **{k: shown[k] for k in ("text", "field", "options")}, "proposed_by": "ai"}

    def set_answer(self, case_id, field, value) -> dict:
        """Tap input: the value becomes pending; the reply is its read-back."""
        with self._tx():
            case = self._load(case_id)
            self._mutable(case)
            try:
                state = dialog.set_answer(case["state"], field, value)
            except ValueError as e:
                raise ServiceError("bad_request", str(e)) from None
            self._apply_state(case, state, field)
        return {"type": "readback", **dialog.prompt(state)}

    def get_case(self, case_id) -> dict:
        with self._tx():
            case = self._load(case_id)
            consents = self._consents(case_id)
            return {"case_id": case_id, "status": case["status"], "lang": case["state"]["lang"],
                    "answers": case["state"]["answers"],
                    "consents": {s: consents.active(s) is not None for s in sorted(SCOPES)},
                    "prompt": _labelled(case["state"], dialog.prompt(case["state"])), "has_statement": case["analysis"] is not None}

    # ---- consent and statement

    def set_consent(self, case_id, scope, granted: bool) -> dict:
        if not isinstance(scope, str) or scope not in SCOPES or not isinstance(granted, bool):
            raise ServiceError("bad_request", "unknown consent scope, or 'granted' is not true/false")
        with self._tx():
            case = self._load(case_id)
            consents = self._consents(case_id)
            if granted:
                consents.grant(scope, PURPOSES[scope], ttl_s=CONSENT_TTL_S)
            else:
                consents.revoke(scope)
                if scope == "upi_statement":
                    self._drop_financial(case, f"owner:{case_id}", "consent_revoked")
                elif scope == "share_with_lender":
                    self._void_approval(case, f"owner:{case_id}", "consent_revoked")
                elif scope == "cafe_assist":
                    self.store.delete_tickets(case_id)
        return self.get_case(case_id)

    def upload_statement(self, case_id, csv_text, margin_pct=25) -> dict:
        """Parse in memory and keep only the derived analysis."""
        with self._tx():
            case = self._load(case_id)
            self._mutable(case)
            self._require(case_id, "upi_statement")
            if type(margin_pct) is not int or not 1 <= margin_pct <= 90:
                raise ServiceError("bad_request", "margin_pct must be a whole number from 1 to 90")
            if isinstance(csv_text, str):
                csv_text = csv_text.removeprefix("﻿")
            _check_statement(csv_text)
            rows = cashflow.parse_statement(csv_text, self._consents(case_id))
            analysis = cashflow.analyse(rows, margin_pct=margin_pct)
            if analysis != case["analysis"]:
                case["cafe_steps"] = 0
            case["analysis"] = analysis
            self._invalidate(case, f"owner:{case_id}", "statement_changed")
            self._audit(case_id).add(f"owner:{case_id}", "STATEMENT_ANALYSED",
                                     {"months": analysis["months"], "margin_pct": margin_pct})
        return analysis

    # ---- review, approval, submission

    def _audit_ai(self, case_id, out):
        """Record each Lyzr call: which agent and how it went, never what was said."""
        if out["reason"] in NOT_SENT:
            return
        with self._tx():
            if self.store.get_case(case_id) is not None:      # erased meanwhile: leave only the tombstone
                self._audit(case_id).add("system", "AI_CALL", {k: out[k] for k in TRACE})

    def _ai_allowed(self, case_id, review=None, state=None) -> bool:
        """Checked just before each agent call. Refuses if `review`, built from `state`, no longer stands."""
        with self._tx():
            case = self._load(case_id)
            if review is not None:
                if "packet" in review:
                    stale = case["review"] != review
                else:                                         # matches only: nothing was stored to compare
                    stale = case["state"] != state or case["analysis"] is not None
                if stale:
                    raise ServiceError("conflict", "the application changed while it was being explained: try again")
            return self._consents(case_id).active("ai_processing") is not None

    def build_review(self, case_id) -> dict:
        """The deterministic review, plus narration that is neither hashed nor stored."""
        review, state = self._review(case_id)
        lang = state["lang"]
        jobs = [("matches", self.agents.explain_matches, review["matches"])]
        if "packet" in review:
            profile = review["packet"]["profile"]
            money = {**review["analysis"], **review["dscr"], **review["packet"]["terms"],
                     "loan_needed": profile["loan_needed"], "risk_band": review["risk"]["band"]}
            jobs = [("cashflow", self.agents.explain_cashflow, money), *jobs,
                    ("memo", self.agents.summarise_memo, {**profile, **money, "schemes": review["matches"]})]
        narration, trace = {"cashflow": None, "matches": None, "memo": None}, []
        failed = False
        for key, narrate, facts in jobs:
            allowed = self._ai_allowed(case_id, review, state)
            out = narrate(facts, lang, use_llm=allowed and not failed)
            if allowed and failed:                            # Lyzr already failed: do not keep the owner waiting
                out["reason"] = "lyzr_error"
            else:
                self._audit_ai(case_id, out)
                failed = out["reason"] == "lyzr_error"
            narration[key] = out["text"]
            trace.append({k: out[k] for k in TRACE})
        self._ai_allowed(case_id, review, state)              # nothing withdrawn during the last call is returned
        return {**review, "narration": narration, "agent_trace": trace}

    def _review(self, case_id):
        """(review, dialog state it was built from), computed and stored in one transaction."""
        with self._tx():
            case = self._load(case_id)
            if case["status"] == SUBMITTED:                  # frozen: show what was submitted
                if case["review"] is None:
                    raise ServiceError("conflict", "the submitted review was deleted with its statement data")
                return case["review"], case["state"]
            try:
                profile = matcher.Profile(**dialog.profile_kwargs(case["state"]))
            except ValueError as e:
                raise ServiceError("conflict", str(e)) from None
            matches = matcher.match(profile)
            matcher.assert_all_cited(matches)
            shown = [{**m, "claims": [asdict(c) for c in m["claims"]]} for m in matches]
            analysis = case["analysis"]
            if analysis is None:
                return {"status": "MATCHES_ONLY", "matches": shown, "labels": ["SIMULATED"]}, case["state"]
            cover = cashflow.dscr(analysis, profile.loan_needed, RATE_PCT, TENURE_MONTHS)
            rating = risk.score(cover["dscr"], analysis["inflow_cv"], analysis["months"])
            packet = {
                "application_id": case["app_id"],
                "profile": {k: v for k, v in asdict(profile).items() if k not in PROTECTED},
                "analysis": {k: v for k, v in analysis.items() if k != "monthly_inflow"},
                "dscr": cover,
                "terms": {"annual_rate_pct": RATE_PCT, "tenure_months": TENURE_MONTHS},
                "risk": rating["band"],
                "schemes": [{"scheme": m["scheme"], "verdict": m["verdict"]} for m in matches],
                "mode": "SIMULATED",
            }
            digest = hash_packet(packet)
            review = {"status": "READY_FOR_OWNER_REVIEW", "matches": shown, "analysis": analysis, "dscr": cover,
                      "risk": rating, "memo": cam.build_cam(profile, analysis, cover, rating, matches),
                      "packet": packet, "packet_hash": digest, "labels": ["SIMULATED"]}
            review = json.loads(json.dumps(review))
            if review != case["review"]:
                approved = self.store.get_approval(case_id)
                if approved != digest:
                    if approved:
                        self._invalidate(case, "system", "packet_changed")
                    case["status"] = REVIEWED
                case["review"] = review
                self.store.save_case(case)
                self._audit(case_id).add("system", "REVIEW_BUILT", {"packet_hash": digest})
        return review, case["state"]

    def request_otp(self, case_id) -> dict:
        with self._tx():
            case = self._load(case_id)
            self._mutable(case)
            if case["review"] is None:
                raise ServiceError("conflict", "build a review with a statement first")
            self._limit_failures(case_id)
            self._limit_otp(case_id, "issue", OTP_ISSUES_PER_WINDOW, "too many code requests: try again later")
            self.store.add_otp_event(case_id, "issue", self.clock())
            otp, salt = f"{secrets.randbelow(10 ** 6):06d}", secrets.token_hex(16)
            self.store.put_otp(case_id, salt, _sha(salt + otp), self.clock() + OTP_TTL_S)
            self._audit(case_id).add("system", "OTP_ISSUED", {"channel": "SIMULATED_SMS"})
        response = {"channel": "SIMULATED_SMS", "expires_in": OTP_TTL_S}
        if self.demo_mode:
            response["demo_otp"] = otp
        return response

    def _check_otp(self, case_id, otp):
        self._limit_failures(case_id)
        row = self.store.get_otp(case_id)
        if row is None:
            why = "no code is active: request a new one"
        elif self.clock() >= row["expires"]:
            why = "the code has expired"
        elif row["attempts"] >= OTP_ATTEMPTS:
            why = "too many attempts: request a new code"
        elif not hmac.compare_digest(_sha(row["salt"] + otp), row["otp_hash"]):
            self.store.count_otp_attempt(case_id)
            self.store.add_otp_event(case_id, "failure", self.clock())
            why = "wrong code"
        else:
            self.store.delete_otp(case_id)                    # single use
            self.store.clear_otp_events(case_id, "failure")
            return
        self._refuse_otp(case_id, why)

    def approve(self, case_id, otp, packet_hash) -> dict:
        if not isinstance(otp, str) or not isinstance(packet_hash, str):
            raise ServiceError("bad_request", "otp and packet_hash must be strings")
        with self._tx():
            case = self._load(case_id)
            self._mutable(case)
            self._require(case_id, "share_with_lender")
            review = case["review"]
            if review is None:
                raise ServiceError("conflict", "there is no current review to approve")
            if packet_hash != review["packet_hash"]:
                raise ServiceError("conflict", "the application changed: read the new review before approving")
            self._check_otp(case_id, otp)
            gate = ApprovalGate(case_id, self._audit(case_id))
            digest = gate.owner_approves(review["packet"], f"owner:{case_id}", otp_ok=True)
            self.store.put_approval(case_id, digest, self.clock())
            case["status"] = APPROVED
            self.store.save_case(case)
        return {"status": APPROVED, "packet_hash": digest}

    def submit(self, case_id) -> dict:
        with self._tx():
            case = self._load(case_id)
            if case["submission"] is not None:
                return case["submission"]
            self._require(case_id, "share_with_lender")
            approved = self.store.get_approval(case_id)
            if case["review"] is None or approved is None:
                self._audit(case_id).add("system", "SUBMIT_BLOCKED", {"reason": "not approved"})
                raise ServiceError("forbidden", "the owner has not approved this application")
            gate = ApprovalGate(case_id, self._audit(case_id))
            gate._approved.add(approved)                      # the gate re-checks it against the packet
            try:
                result = gate.submit(case["review"]["packet"], CHANNEL, self._consents(case_id))
            except PermissionError as e:
                raise ServiceError("forbidden", str(e)) from None
            result.update(application_id=case["app_id"], mode="SIMULATED")
            case["status"], case["submission"] = SUBMITTED, result
            self.store.save_case(case)
        return result

    # ---- JanAI Café assistance (can assist, can never approve or submit)

    def cafe_ticket(self, case_id) -> dict:
        with self._tx():
            case = self._load(case_id)
            grant = self._require(case_id, "cafe_assist")
            now = self.clock()
            if now >= grant["expires"]:                       # lapsed since it was read
                raise ServiceError("consent_required", "no valid consent for 'cafe_assist'")
            expires = min(now + TICKET_TTL_S, grant["expires"])
            if not case["state"]["done"]:
                raise ServiceError("conflict", "complete the questions before asking for a Cafe code")
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            self.store.delete_tickets(case_id)                # one live code per case
            self.store.put_ticket(_sha(code), case_id, expires)
            self._audit(case_id).add(f"owner:{case_id}", "CAFE_TICKET_ISSUED", {})
        payload = json.dumps({"app": case["app_id"], "code": code, "mode": "SIMULATED"}, separators=(",", ":"))
        return {"code": code, "expires_in": int(expires - now),
                "qr_text": base64.urlsafe_b64encode(payload.encode()).decode()}

    def _ticket(self, code):
        return self.store.get_ticket(_sha(code.strip().upper())) if isinstance(code, str) else None

    def cafe_code_known(self, code) -> bool:
        """Whether a ticket exists, live or not (for the HTTP layer to count guesses). Grants nothing."""
        return self._ticket(code) is not None

    def _ticket_case(self, code, operator_id):
        if not isinstance(operator_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", operator_id):
            raise ServiceError("bad_request", "operator_id must be 1-40 letters, digits, dots, dashes or underscores")
        ticket = self._ticket(code)
        if ticket is None:
            raise ServiceError("not_found", "no such Cafe code")
        if self.clock() >= ticket["expires"]:
            raise ServiceError("forbidden", "the Cafe code has expired")
        case = self._load(ticket["case_id"])
        self._require(case["case_id"], "cafe_assist")
        return case

    @staticmethod
    def _cafe_view(case) -> dict:
        """Everything an operator may see. No statement, analysis, risk, gender or category."""
        answers = case["state"]["answers"]
        return {"application_id": case["app_id"], "requested_amount": answers.get("loan_needed"),
                "sector": answers.get("sector"), "document_checklist": list(cam.DOC_CHECKLIST),
                "steps": [{"step": s, "status": "DONE_SIMULATED" if i < case["cafe_steps"] else "PENDING"}
                          for i, s in enumerate(CAFE_STEPS)],
                "operator_can_approve": False}

    def cafe_open(self, code, operator_id) -> dict:
        with self._tx():
            case = self._ticket_case(code, operator_id)
            self._audit(case["case_id"]).add(f"cafe:{operator_id}", "CAFE_OPENED", {})
            case_id, view, lang = case["case_id"], self._cafe_view(case), case["state"]["lang"]
            allowed = self._consents(case_id).active("ai_processing") is not None
        guide = self.agents.cafe_guide(view, lang, use_llm=allowed)
        self._audit_ai(case_id, guide)
        with self._tx():                                      # access may have been withdrawn meanwhile
            case = self._ticket_case(code, operator_id)
            current = self._cafe_view(case)
            if current != view:                               # stale: describe what is there now, locally
                guide = self.agents.cafe_guide(current, case["state"]["lang"], use_llm=False)
            return {**current, "guide": guide["text"], "guide_source": guide["source"]}

    def cafe_step(self, code, operator_id, step) -> dict:
        """Record the next SIMULATED step. Repeating a finished step changes nothing."""
        with self._tx():
            case = self._ticket_case(code, operator_id)
            if step not in CAFE_STEPS:
                raise ServiceError("bad_request", "unknown step")
            position = CAFE_STEPS.index(step)
            if position > case["cafe_steps"]:
                raise ServiceError("conflict", "complete the earlier steps first")
            if position == case["cafe_steps"]:
                case["cafe_steps"] += 1
                self.store.save_case(case)
                self._audit(case["case_id"]).add(f"cafe:{operator_id}", "CAFE_STEP",
                                                 {"step": step, "mode": "SIMULATED"})
            return self._cafe_view(case)

    # ---- audit and erasure

    def audit_trail(self, case_id) -> dict:
        with self._tx():
            self._check_id(case_id)
            log = self._audit(case_id)
            entries = log.rows
            if not entries:                                   # an erased case still has its tombstone
                self._find(case_id)
            return {"entries": entries, "valid": log.verify()}

    def erase_case(self, case_id) -> dict:
        with self._tx():
            self._find(case_id)
            self.store.erase(case_id)
            self._audit(case_id).add(f"owner:{case_id}", "CASE_ERASED", {})
        return {"case_id": case_id, "erased": True}
