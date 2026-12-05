"""Lyzr agent layer. Every test uses a fake transport: nothing here touches the network."""
import io
import json
import os
import sys
import threading
import traceback
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(1, os.path.dirname(os.path.abspath(__file__)))      # for test_service helpers
from app import dialog, lyzr
from app.agents import MATCHES_FOOTER, AgentHub
from app.lyzr import LyzrClient, LyzrError
from app.service import CaseService
from test_service import ANSWERS, CSV, Base

KEY = "sk-test-DO-NOT-LEAK"
ENV = {"LYZR_API_KEY": KEY, "LYZR_AGENT_INTAKE": "ag-intake", "LYZR_AGENT_CASHFLOW": "ag-cashflow",
       "LYZR_AGENT_MATCHER": "ag-matcher", "LYZR_AGENT_CAM": "ag-cam", "LYZR_AGENT_CAFE": "ag-cafe"}
LANGS = dialog.LANGS

CASHFLOW = {"months": 6, "avg_monthly_inflow": 75000, "inflow_cv": 0.08, "excluded_non_business_credits": 200000,
            "monthly_surplus": 18750, "margin_pct_assumed": 25, "loan_needed": 500000, "annual_rate_pct": 18.0,
            "tenure_months": 36, "emi": 18076, "dscr": 1.04, "risk_band": "MEDIUM"}
MATCHES = [
    {"scheme": "MUDRA", "verdict": "ELIGIBLE", "tier": "Kishore", "claims": [
        {"text": "Requested amount falls in the Kishore tier.", "cites": [{"rule": "MUDRA-1", "status": "VERIFIED"}]}]},
    {"scheme": "PMEGP", "verdict": "ELIGIBLE", "subsidy_estimate": 175000, "subsidy_rate_pct": 35, "claims": [
        {"text": "Project cost cap for manufacturing: Rs 5,000,000.", "cites": [{"rule": "PMEGP-1", "status": "VERIFIED"}]},
        {"text": "Special category, rural: subsidy 35% (estimate Rs 175,000, margin money).",
         "cites": [{"rule": "PMEGP-3", "status": "VERIFIED"}]}]},
    {"scheme": "Stand-Up India", "verdict": "CHECK_WITH_BANK", "claims": [
        {"text": "Profile fits eligibility and loan-size band.", "cites": [{"rule": "SUI-1", "status": "VERIFIED"}]}]},
]
CAFE = {"application_id": "APP-DEADBEEF", "requested_amount": 500000, "sector": "manufacturing",
        "document_checklist": ["12-month UPI/bank statement (consented export)", "Address proof"],
        "steps": [{"step": "ekyc", "status": "PENDING"}], "operator_can_approve": False}
NARRATORS = (("explain_cashflow", CASHFLOW, "cashflow"), ("explain_matches", MATCHES, "matcher"),
             ("summarise_memo", {**CASHFLOW, "schemes": MATCHES}, "cam"), ("cafe_guide", CAFE, "cafe"))


class Fake:
    """Transport double: `reply` is the agent's text, or a function of the request payload."""

    def __init__(self, reply="All good.", statuses=()):
        self.reply, self.statuses, self.calls = reply, list(statuses), []

    def __call__(self, url, headers, body, timeout):
        payload = json.loads(body)
        self.calls.append({"url": url, "headers": headers, "body": body.decode(), "payload": payload, "timeout": timeout})
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, BaseException):
            raise status
        text = self.reply(payload) if callable(self.reply) else self.reply
        return status, json.dumps({"response": text}).encode() if status == 200 else b"nope " + KEY.encode()


def hub(reply="All good.", statuses=(), env=ENV):
    fake = Fake(reply, statuses)
    return AgentHub.from_env(env, transport=fake), fake


class Client(unittest.TestCase):
    def chat(self, fake):
        return LyzrClient(KEY, transport=fake).chat("ag-1", "sess-1", "hello")

    def failure(self, fake):
        with self.assertRaises(LyzrError) as ctx:
            self.chat(fake)
        shown = "".join(traceback.format_exception(ctx.exception)) + repr(ctx.exception)
        self.assertNotIn(KEY, shown)
        self.assertIsNone(ctx.exception.__context__)

    def test_success(self):
        fake = Fake("namaste")
        self.assertEqual(self.chat(fake), "namaste")
        call, = fake.calls
        self.assertEqual(call["url"], "https://agent-prod.studio.lyzr.ai/v3/inference/chat/")
        self.assertEqual(call["headers"], {"x-api-key": KEY, "Content-Type": "application/json"})
        self.assertEqual(call["payload"], {"user_id": "udyami-demo", "agent_id": "ag-1", "session_id": "sess-1",
                                           "message": "hello"})
        self.assertEqual(call["timeout"], 20)

    def test_retry_once_on_5xx_and_network_error(self):
        for first in (500, 503, urllib.error.URLError("down"), TimeoutError()):
            with self.subTest(first=repr(first)):
                fake = Fake("ok", [first])
                self.assertEqual(self.chat(fake), "ok")
                self.assertEqual(len(fake.calls), 2)
        for statuses in ([500, 500], [OSError("x"), 502]):
            fake = Fake("ok", statuses)
            self.failure(fake)
            self.assertEqual(len(fake.calls), 2)

    def test_no_retry_on_4xx_or_redirect(self):
        for status in (302, 400, 401, 429):
            fake = Fake("ok", [status])
            self.failure(fake)
            self.assertEqual(len(fake.calls), 1, status)

    def test_key_never_in_errors(self):
        self.failure(Fake("ok", [ValueError(f"Invalid header value {KEY}")]))
        self.failure(Fake("ok", [OSError(KEY), OSError(KEY)]))

    def test_bad_response_bodies(self):
        for body in (b"", b"<html>", b"[]", b"{}", b'{"response": 5}', b"[" * 100_000):
            with self.subTest(body=body[:20]):
                self.failure(lambda *a, body=body: (200, body))

    def test_default_transport_never_follows_redirects(self):
        # a redirect would carry x-api-key to another host
        handler = next(h for h in lyzr._OPENER.handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.test/"))

    def test_default_transport(self):
        error = urllib.error.HTTPError("u", 401, "no", {}, io.BytesIO(b"denied"))
        with mock.patch.object(lyzr._OPENER, "open", side_effect=error) as opened:
            self.assertEqual(lyzr._urllib_transport("https://x.test/", {"x-api-key": KEY}, b"{}", 20), (401, b""))
        request = opened.call_args.args[0]
        self.assertEqual((request.get_method(), request.data, opened.call_args.kwargs["timeout"]), ("POST", b"{}", 20))
        response = mock.MagicMock(status=200)
        response.__enter__.return_value = response
        response.read.return_value = b'{"response": "hi"}'
        with mock.patch.object(lyzr._OPENER, "open", return_value=response):
            self.assertEqual(LyzrClient(KEY).chat("a", "s", "m"), "hi")


class Config(unittest.TestCase):
    def test_configured(self):
        self.assertTrue(AgentHub.from_env(ENV).configured)
        for env in ({}, {"LYZR_API_KEY": KEY}, {**ENV, "LYZR_API_KEY": "  "},
                    {k: v for k, v in ENV.items() if k == "LYZR_AGENT_CAM"}):
            self.assertFalse(AgentHub.from_env(env).configured, env.keys())
        self.assertFalse(AgentHub().configured)

    def test_user_id_is_never_an_email(self):
        for given, sent in ((None, "udyami-demo"), ("team-7", "team-7"), ("someone@example.com", "udyami-demo")):
            agents, fake = hub(env={**ENV, **({"LYZR_USER_ID": given} if given else {})})
            agents.explain_cashflow(CASHFLOW, "en", use_llm=True)
            self.assertEqual(fake.calls[0]["payload"]["user_id"], sent)

    def test_each_agent_uses_its_own_id_and_a_fresh_session(self):
        agents, fake = hub()
        for method, facts, name in NARRATORS:
            out = getattr(agents, method)(facts, "en", use_llm=True)
            self.assertEqual((out["source"], out["agent"], out["reason"]), ("lyzr", name, None))
        agents.extract("sector", "we weld gates", "en", use_llm=True)
        self.assertEqual([c["payload"]["agent_id"] for c in fake.calls],
                         ["ag-cashflow", "ag-matcher", "ag-cam", "ag-cafe", "ag-intake"])
        self.assertEqual(len({c["payload"]["session_id"] for c in fake.calls}), 5)


class Fallbacks(unittest.TestCase):
    def check(self, agents, reason, use_llm=True):
        for method, facts, name in NARRATORS:
            out = getattr(agents, method)(facts, "en", use_llm=use_llm)
            self.assertEqual((out["source"], out["agent"], out["reason"]), ("fallback", name, reason), method)
            self.assertTrue(out["text"])
        out = agents.extract("sector", "we weld gates", "en", use_llm=use_llm)
        self.assertEqual(out, {"value": None, "source": "fallback", "agent": "intake", "reason": reason})

    def test_no_key_missing_ids_errors_and_no_consent(self):
        self.check(AgentHub(), "not_configured")
        self.check(hub(env={"LYZR_API_KEY": KEY})[0], "not_configured")
        self.check(hub(statuses=[401] * 5)[0], "lyzr_error")
        self.check(hub(statuses=[OSError()] * 10)[0], "lyzr_error")
        agents, fake = hub()
        self.check(agents, "no_consent", use_llm=False)
        self.assertEqual(fake.calls, [])

    def test_templates_in_all_languages_are_grounded(self):
        shareable = [MATCHES[0], {"scheme": "PMEGP", "verdict": "ELIGIBLE", "claims": MATCHES[1]["claims"][:1]}]
        for method, facts, _ in NARRATORS:
            if method == "explain_matches":
                facts = shareable                   # only what the model is shown
            texts = [getattr(AgentHub(), method)(facts, lang, use_llm=True)["text"] for lang in LANGS]
            self.assertEqual(len(set(texts)), len(LANGS), method)
            for lang, text in zip(LANGS, texts):
                with self.subTest(method=method, lang=lang):
                    # the same text, had the model said it, passes the guard
                    out = getattr(hub(text)[0], method)(facts, lang, use_llm=True)
                    self.assertIsNone(out["reason"], text)

    def test_templates_survive_missing_facts(self):
        for method, _, _ in NARRATORS:
            for facts in ({}, [] if method == "explain_matches" else {"dscr": None, "sector": None}):
                self.assertTrue(getattr(AgentHub(), method)(facts, "hi", use_llm=True)["text"])


class Guard(unittest.TestCase):
    def reason(self, text, method="explain_cashflow", facts=CASHFLOW):
        out = getattr(hub(text)[0], method)(facts, "en", use_llm=True)
        if out["reason"]:
            self.assertEqual(out["text"], getattr(AgentHub(), method)(facts, "en", use_llm=True)["text"])
        return out["reason"]

    def test_grounded_numbers_in_any_script_or_grouping(self):
        for text in ("Income is ₹75,000 a month over 6 months; EMI 18,076; cover 1.04.",
                     "आय ₹७५,००० है, अवधि ६ महीने।", "ಆದಾಯ ೭೫೦೦೦.", "வருமானம் ௭௫,௦௦௦.", "ఆదాయం ౭౫,౦౦౦.",
                     "You asked for 5 lakh (₹5,00,000) at 18% for 36 months.", "Cover is 1.040.",
                     "You asked for ৫,০০,০০০."):
            self.assertIsNone(self.reason(text), text)

    def test_invented_numbers(self):
        for text in ("Income is ₹80,000.", "आय ₹८०,००० है।", "You need 5 crore.", "You need 6 thousand.",
                     "Surplus is -18750.", "About ½ is profit.", "Rate is 18.5%.", "Over ௰ months.", "In 2 weeks."):
            self.assertEqual(self.reason(text), "ungrounded_number", text)

    def test_rule_ids(self):
        self.assertIsNone(self.reason("MUDRA fits (MUDRA-1).", "explain_matches", MATCHES))
        for text in ("See MUDRA-9.", "See PMEGP‑7.", "see xyz-1", "See SUI-1.", "See PMEGP-3."):
            self.assertEqual(self.reason(text, "explain_matches", MATCHES), "unknown_rule", text)

    def test_outcome_claims(self):
        for text in ("Your loan is approved.", "APPROVED!", "Appro​ved.", "Subsidy guaranteed.", "It was sanctioned.",
                     "The bank will approve it.", "You will get the loan.", "Your application was rejected.",
                     "Approval is certain.", "Your loan is sanction ready.", "The bank approves your loan.",
                     "आपका ऋण मंज़ूर हो गया है।", "ನಿಮ್ಮ ಸಾಲ ಮಂಜೂರಾಗಿದೆ.", "உங்கள் கடன் அங்கீகரிக்கப்பட்டது.",
                     "మీ రుణం మంజూరైంది."):
            self.assertEqual(self.reason(text), "forbidden_claim", text)
        self.assertIsNone(self.reason("Only you can approve. CGTMSE is a credit guarantee for the lender."))

    def test_length_and_empty(self):
        self.assertIsNone(self.reason("a" * 1200))
        self.assertEqual(self.reason("a" * 1201), "too_long")
        self.assertEqual(self.reason("  "), "empty_response")
        self.assertEqual(self.reason("bad \ud800"), "bad_text")


class Extract(unittest.TestCase):
    def extract(self, reply, field="sector"):
        return hub(reply)[0].extract(field, "we weld gates", "en", use_llm=True)

    def test_strict_json_validated_by_the_dialog(self):
        self.assertEqual(self.extract('{"value": "manufacturing"}'),
                         {"value": "manufacturing", "source": "lyzr", "agent": "intake", "reason": None})
        self.assertEqual(self.extract('{"value": 500000}', "loan_needed")["value"], 500_000)
        self.assertIs(self.extract('{"value": false}', "prior_tarun_repaid")["value"], False)
        for reply, field, reason in (
                ('```json\n{"value": "service"}\n```', "sector", "bad_json"), ('"service"', "sector", "bad_json"),
                ('{"value": "service", "approve": true}', "sector", "bad_json"), ("{}", "sector", "bad_json"),
                ("[" * 100_000, "sector", "bad_json"), ('{"value": null}', "sector", "no_value"),
                ('{"value": "mining"}', "sector", "invalid_value"), ('{"value": {"a": 1}}', "sector", "invalid_value"),
                ('{"value": "5 lakh"}', "loan_needed", "invalid_value"), ('{"value": 5}', "loan_needed", "invalid_value"),
                ('{"value": 1}', "in_default", "invalid_value"), ('{"value": NaN}', "loan_needed", "invalid_value")):
            out = self.extract(reply, field)
            self.assertEqual((out["value"], out["source"], out["reason"]), (None, "fallback", reason), reply[:30])

    def test_protected_fields_are_never_sent(self):
        agents, fake = hub('{"value": "FEMALE"}')
        for field in ("gender", "category", "age"):
            self.assertEqual(agents.extract(field, "I am a woman", "en", use_llm=True)["reason"], "protected_field")
        self.assertEqual(fake.calls, [])

    def test_payload_holds_only_the_utterance_and_the_question(self):
        agents, fake = hub('{"value": "service"}')
        agents.extract("sector", "we repair phones", "kn", use_llm=True)
        message = json.loads(fake.calls[0]["payload"]["message"])
        self.assertEqual(message, {"task": "extract", "language": "kn", "field": "sector", "kind": "choice",
                                   "allowed": ["manufacturing", "service", "trading", "agri_allied"],
                                   "utterance": "we repair phones"})


class Privacy(unittest.TestCase):
    def test_facts_are_whitelisted_before_sending(self):
        agents, fake = hub()
        extra = {"gender": "FEMALE", "category": "OBC", "age": 41, "case_id": "c" * 32, "note": "zzfree",
                 "rows": [{"desc": "zzrow"}], "monthly_inflow": {"2026-01": 1}}
        agents.explain_cashflow({**CASHFLOW, **extra}, "en", use_llm=True)
        agents.summarise_memo({**CASHFLOW, **extra, "schemes": [{**m, **extra} for m in MATCHES]}, "en", use_llm=True)
        matched = agents.explain_matches([{**m, **extra} for m in MATCHES], "en", use_llm=True)
        agents.cafe_guide({**CAFE, **extra}, "en", use_llm=True)
        sent = " ".join(c["payload"]["message"] for c in fake.calls)
        for secret in ("FEMALE", "OBC", '"age"', "gender", "case_id", "zzfree", "zzrow", '"monthly_inflow"', "2026-01", "APP-",
                       "Special", "subsidy", "175", "PMEGP-3", "Stand-Up", "SUI"):
            self.assertNotIn(secret, sent)
        # what depends on gender / social category is added on this side instead
        for local in ("Stand-Up India", "1,75,000"):
            self.assertIn(local, matched["text"])
            self.assertTrue(matched["text"].startswith("All good."))


class Wired(Base):
    def wire(self, reply="All good.", statuses=()):
        agents, self.fake = hub(reply, statuses)
        self.svc = CaseService(self.store, clock=self.clock, agents=agents)

    def asked(self, cid, *scopes):
        for scope in scopes:
            self.svc.set_consent(cid, scope, True)

    def full_flow(self, *scopes):
        cid = self.profile_case()
        self.asked(cid, "upi_statement", "share_with_lender", "cafe_assist", *scopes)
        self.svc.upload_statement(cid, CSV)
        return cid, self.svc.build_review(cid)

    def test_no_consent_means_no_call(self):
        self.wire()
        cid = self.new_case()
        self.assertEqual(self.svc.dialog_turn(cid, "we weld gates")["type"], "retry")
        cid, review = self.full_flow()
        view = self.svc.cafe_open(self.svc.cafe_ticket(cid)["code"], "op1")
        self.assertEqual(self.fake.calls, [])
        self.assertEqual({t["reason"] for t in review["agent_trace"]}, {"no_consent"})
        self.assertTrue(view["guide"])

    def test_full_review_with_no_key(self):
        cid, review = self.full_flow("ai_processing")                  # default agents: no key at all
        self.assertEqual(set(review["narration"]), {"cashflow", "matches", "memo"})
        self.assertTrue(all(review["narration"].values()))
        self.assertEqual(review["agent_trace"],
                         [{"agent": a, "source": "fallback", "reason": "not_configured"}
                          for a in ("cashflow", "matcher", "cam")])
        self.svc.approve(cid, self.svc.request_otp(cid)["demo_otp"], review["packet_hash"])
        self.assertEqual(self.svc.submit(cid)["status"], "SUBMITTED_SIMULATED")
        view = self.svc.cafe_open(self.svc.cafe_ticket(cid)["code"], "op1")
        self.assertTrue(view["guide"])

    def test_matches_only_narrates_matches_only(self):
        self.wire()
        cid = self.profile_case()
        self.asked(cid, "ai_processing")
        review = self.svc.build_review(cid)
        self.assertEqual(review["status"], "MATCHES_ONLY")
        self.assertEqual((review["narration"]["cashflow"], review["narration"]["memo"]), (None, None))
        self.assertEqual([t["agent"] for t in review["agent_trace"]], ["matcher"])
        self.assertEqual(len(self.fake.calls), 1)

    def test_narration_is_not_hashed_or_stored(self):
        self.wire()
        cid, review = self.full_flow("ai_processing")
        self.assertEqual(review["narration"]["cashflow"], "All good.")
        self.assertEqual([t["source"] for t in review["agent_trace"]], ["lyzr"] * 3)
        self.assertNotIn("narration", review["packet"])
        self.assertNotIn("All good.", self.sql("SELECT review FROM cases WHERE case_id = ?", cid)[0][0])
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.svc.approve(cid, otp, review["packet_hash"])
        self.fake.reply = "Different words."
        self.assertEqual(self.svc.build_review(cid)["packet_hash"], review["packet_hash"])
        self.assertEqual(self.status(cid), "APPROVED")

    def test_protected_data_absent_from_every_payload(self):
        self.wire(lambda p: '{"value": null}' if p["agent_id"] == "ag-intake" else "All good.")
        cid = self.new_case()
        self.asked(cid, "ai_processing", "upi_statement", "cafe_assist")
        answers = [a if a != "34" else "41" for a in ANSWERS]
        for field, text in zip(("sector", "loan_needed", "greenfield", "location", "age", "gender", "category",
                                "in_default"), answers):
            self.svc.dialog_turn(cid, f"hmm zz{field}")                  # every question is mumbled once
            self.svc.dialog_turn(cid, text)
            self.svc.dialog_turn(cid, "yes")
        self.svc.upload_statement(cid, CSV)
        app_id = self.svc.build_review(cid)["packet"]["application_id"]
        self.svc.cafe_open(self.svc.cafe_ticket(cid)["code"], "op1")
        self.assertEqual({c["payload"]["agent_id"] for c in self.fake.calls},
                         {"ag-intake", "ag-cashflow", "ag-matcher", "ag-cam", "ag-cafe"})
        for call in self.fake.calls:
            sent = call["body"].lower()
            for secret in ("female", "obc", "gender", '\\"age\\"', "zzage", "zzgender", "zzcategory", "41 ",
                           "subsidy", "special", "stand-up", cid, app_id.lower(), "zzmarker", "op1"):
                self.assertNotIn(secret, sent)

    def test_extraction_only_on_retry_and_still_needs_confirmation(self):
        self.wire('{"value": "manufacturing"}')
        cid = self.new_case()
        self.asked(cid, "ai_processing")
        self.assertEqual(self.svc.dialog_turn(cid, "trading")["type"], "readback")
        self.assertEqual(self.fake.calls, [])
        self.svc.dialog_turn(cid, "no")
        reply = self.svc.dialog_turn(cid, "we weld gates")
        self.assertEqual(set(reply), {"type", "text", "field", "options", "proposed_by"})
        self.assertEqual((reply["type"], reply["field"]), ("readback", "sector"))
        self.assertIn("Manufacturing", reply["text"])
        self.assertEqual(self.svc.get_case(cid)["answers"], {})
        self.svc.dialog_turn(cid, "yes")
        self.assertEqual(self.svc.get_case(cid)["answers"], {"sector": "manufacturing"})

    def test_unusable_extraction_keeps_the_retry(self):
        for reply, statuses, field_reply in (('{"value": "mining"}', (), "x"), ("nonsense", (), "y"),
                                             ('{"value": "service"}', (401,), "z")):
            self.wire(reply, statuses)
            cid = self.new_case()
            self.asked(cid, "ai_processing")
            out = self.svc.dialog_turn(cid, field_reply)
            self.assertEqual((out["type"], self.svc.get_case(cid)["prompt"]["kind"]), ("retry", "choice"))
            self.assertEqual(self.store.get_case(cid)["state"]["pending"], None)

    def test_inapplicable_extraction_keeps_the_retry(self):
        self.wire('{"value": true}')
        cid = self.new_case()
        self.asked(cid, "ai_processing")
        state = self.store.get_case(cid)
        state["state"]["answers"] = {"loan_needed": 500_000}             # Tarun question does not apply
        state["state"]["pending"] = None
        self.store.save_case(state)
        with mock.patch.object(dialog, "current_field", return_value="prior_tarun_repaid"), \
             mock.patch.object(dialog, "turn", side_effect=lambda s, t: (s, {"type": "retry", "text": "?",
                                                                           "field": "prior_tarun_repaid", "options": []})):
            self.assertEqual(self.svc.dialog_turn(cid, "hmm")["type"], "retry")

    def lock_is_free(self):
        got = []

        def grab():
            if self.store._lock.acquire(timeout=1):
                got.append(True)
                self.store._lock.release()
        thread = threading.Thread(target=grab)
        thread.start()
        thread.join()
        return bool(got) and not self.store._db.in_transaction

    def test_no_network_call_under_the_store_lock(self):
        free = []

        def reply(payload):
            free.append(self.lock_is_free())
            return '{"value": "manufacturing"}' if payload["agent_id"] == "ag-intake" else "All good."
        self.wire(reply)
        cid = self.new_case()
        self.asked(cid, "ai_processing")
        self.svc.dialog_turn(cid, "we weld gates")
        cid, _ = self.full_flow("ai_processing")
        self.svc.cafe_open(self.svc.cafe_ticket(cid)["code"], "op1")
        self.assertEqual(free, [True] * 5)

    def during_call(self, action):
        """Run `action` (as another request would) while the first agent call is in flight."""
        done = []

        def reply(payload):
            if not done:
                done.append(True)
                action()
            return '{"value": "manufacturing"}' if payload["agent_id"] == "ag-intake" else "All good."
        self.wire(reply)

    def test_answer_changed_during_extraction_wins(self):
        self.during_call(lambda: self.svc.set_answer(cid, "sector", "trading"))
        cid = self.new_case()
        self.asked(cid, "ai_processing")
        self.assertEqual(self.svc.dialog_turn(cid, "we weld gates")["type"], "retry")
        self.assertEqual(self.store.get_case(cid)["state"]["pending"], {"field": "sector", "value": "trading"})

    def test_ai_consent_revoked_during_extraction_discards_it(self):
        self.during_call(lambda: self.svc.set_consent(cid, "ai_processing", False))
        cid = self.new_case()
        self.asked(cid, "ai_processing")
        self.assertEqual(self.svc.dialog_turn(cid, "we weld gates")["type"], "retry")
        self.assertIsNone(self.store.get_case(cid)["state"]["pending"])

    def test_ai_consent_revoked_during_review_stops_further_calls(self):
        self.during_call(lambda: self.svc.set_consent(cid, "ai_processing", False))
        cid = self.profile_case()
        self.asked(cid, "ai_processing", "upi_statement")
        self.svc.upload_statement(cid, CSV)
        review = self.svc.build_review(cid)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual([t["reason"] for t in review["agent_trace"]], [None, "no_consent", "no_consent"])

    def test_statement_revoked_during_review_returns_no_financial_data(self):
        self.during_call(lambda: self.svc.set_consent(cid, "upi_statement", False))
        cid = self.profile_case()
        self.asked(cid, "ai_processing", "upi_statement")
        self.svc.upload_statement(cid, CSV)
        self.code("conflict", self.svc.build_review, cid)
        self.assertEqual([c["payload"]["agent_id"] for c in self.fake.calls], ["ag-cashflow"])

    def test_cafe_access_revoked_during_guide(self):
        self.during_call(lambda: self.svc.set_consent(cid, "cafe_assist", False))
        cid = self.profile_case()
        self.asked(cid, "ai_processing", "cafe_assist")
        code = self.svc.cafe_ticket(cid)["code"]
        self.code("not_found", self.svc.cafe_open, code, "op1")


class Round1Guard(unittest.TestCase):
    FACTS = {**CASHFLOW, "months": 6}

    def reason(self, text):
        return hub(text)[0].explain_cashflow(self.FACTS, "en", use_llm=True)["reason"]

    def test_loan_promises(self):
        for text in ("You'll get the loan.", "You’ll get the loan.", "Your loan is __approved__.", "Approval granted.",
                     "Your loan has been passed.", "Your loan is accepted by the bank.",
                     "The loan will definitely be given to you.", "Your loan is **appro**ved.",
                     "आपका लोन पास हो गया है", "आपको लोन मिल जाएगा", "ನಿಮಗೆ ಸಾಲ ಸಿಗಲಿದೆ",
                     "உங்களுக்கு கடன் கிடைத்துவிடும்", "మీకు లోన్ వస్తుంది",
                     "Congratulations, the money is yours.", "Your loan's through.", "Loan pakka milega.",
                     "आपका लोन पक्का है"):
            with self.subTest(text):
                self.assertEqual(self.reason(text), "forbidden_claim")

    def test_money_units_must_follow_a_grounded_number(self):
        for text in ("₹6 **crore**", "₹6 (lakh)", "₹6 [lakh]", "₹6, crore", "₹6 - crore", '6 "lakh"', "6.crore",
                     "6 million", "6 billion", "6 hundred", "6mn", "six crore", "पाँच करोड़", "ಐದು ಲಕ್ಷ",
                     "ஐந்து லட்சம்", "ఐదు లక్షలు", "५ सौ", "a few lakh", "crores of rupees", "fifty rupees",
                     "रुपये पचास", "₹ six"):
            with self.subTest(text):
                self.assertEqual(self.reason(text), "ungrounded_number")
        for text in ("You asked for ₹5 lakh.", "You asked for 5 **lakh** rupees.", "Amount (5,00,000), 6 months.",
                     "5lakh requested.", "Only one step is left."):
            with self.subTest(text):
                self.assertIsNone(self.reason(text))

    def test_asking_for_secrets(self):
        for text in ("Share your OTP.", "Tell me the PIN.", "Send your password.", "Type your Aadhaar number.",
                     "Give the one-time code.", "अपना ओटीपी बताएँ", "अपना आधार नंबर दें", "ನಿಮ್ಮ ಒಟಿಪಿ ಹೇಳಿ",
                     "ನಿಮ್ಮ ಆಧಾರ್ ಕೊಡಿ", "உங்கள் ஓடிபி சொல்லுங்கள்", "உங்கள் ஆதார் எண்", "మీ పాస్‌వర్డ్ చెప్పండి",
                     "మీ ఆధార్ ఇవ్వండి"):
            with self.subTest(text):
                self.assertEqual(self.reason(text), "asks_for_secret")
        for text in ("योजना आय के आधार पर देखी गई है।", "ఆదాయం ఆధారంగా చూశాము.", "Keep spinning up your shop."):
            with self.subTest(text):
                self.assertIsNone(self.reason(text))

    def test_matches_footer_on_lyzr_success(self):
        for lang in LANGS:
            out = hub()[0].explain_matches(MATCHES, lang, use_llm=True)
            self.assertEqual(out["source"], "lyzr")
            self.assertTrue(out["text"].endswith(MATCHES_FOOTER[lang]))

    def test_use_llm_must_be_stated(self):
        agents, fake = hub()
        for method, facts, _ in NARRATORS:
            self.assertRaises(TypeError, getattr(agents, method), facts, "en")
        self.assertRaises(TypeError, agents.extract, "sector", "x", "en")
        self.assertEqual(fake.calls, [])


class Round2Guard(unittest.TestCase):
    def reasons(self, expected, *texts):
        for text in texts:
            with self.subTest(text):
                self.assertEqual(hub(text)[0].explain_cashflow(CASHFLOW, "en", use_llm=True)["reason"], expected)

    def test_loan_given(self):
        self.reasons("forbidden_claim", "Your loan has been given.", "Your loan has been given by the bank.",
                     "The loan has been given.", "Loan is given.", "Your loan was given.")

    def test_secret_before_a_danda(self):
        self.reasons("asks_for_secret", "अपना पिन।", "हमें भेजें अपना आधार।", "कृपया बताएँ अपना पिन॥",
                     "अपना आधार॥")
        self.reasons(None, "यह आधारित है।", "आय के आधार पर देखा गया।")

    def test_ordinary_words_are_not_loan_promises_or_units(self):
        self.reasons(None, "అప్పుడు ఈ వస్తువులు చూడండి.", "రుణం కోసం ఈ వస్తువులు చూడండి.", "You lack one document.",
                     "Records for 6 months, lacking nothing.", "6 lack", "వేలిముద్ర ఇవ్వండి.", "6 వేలిముద్ర",
                     "మీ లక్ష్యం మంచిది.", "உங்கள் லட்சியம் நல்லது.")
        self.reasons("forbidden_claim", "మీకు అప్పు వస్తుంది.", "మీకు రుణం వస్తుంది.")

    def test_suffixed_units_are_still_units(self):
        self.reasons("ungrounded_number", "6 lakhs", "6 lacs", "6 crores", "6 thousands", "6 लाखों", "लाखों रुपये",
                     "करोड़ों", "हज़ारों", "6 ಲಕ್ಷಗಳು", "ಸಾವಿರಾರು", "ಲಕ್ಷಾಂತರ", "6 ಕೋಟಿಯ", "6 లక్షల", "6 వేలకు",
                     "వేలాది", "లక్షా", "6 లక్షలు", "6 லட்சத்து", "6 ஆயிரத்தில்", "6 கோடிக்கு")
        self.reasons(None, "5 लाख", "5 ಲಕ್ಷದ", "5 లక్షలకు", "5 லட்சம்", "5 lakhs")


class Round1Client(unittest.TestCase):
    def test_extraction_is_short_and_not_retried(self):
        agents, fake = hub(statuses=[500, 500])
        agents.extract("sector", "we weld gates", "en", use_llm=True)
        self.assertEqual([c["timeout"] for c in fake.calls], [8])

    def test_overall_deadline(self):
        for spent, timeouts in ((12, [20, 18]), (31, [20])):
            now, seen = [100.0], []

            def slow(url, headers, body, timeout):
                seen.append(timeout)
                now[0] += spent
                return 500, b""
            with mock.patch.object(lyzr.time, "monotonic", lambda: now[0]):
                self.assertRaises(LyzrError, LyzrClient(KEY, transport=slow).chat, "a", "s", "m")
            self.assertEqual(seen, timeouts)


class Round1Wired(Base):
    wire, asked, during_call = Wired.wire, Wired.asked, Wired.during_call

    def asking(self, value='{"value": "manufacturing"}', *scopes):
        self.wire(value)
        cid = self.new_case()
        self.asked(cid, "ai_processing", *scopes)
        return cid

    def to_field(self, cid, count):
        for text in ANSWERS[:count]:
            self.svc.dialog_turn(cid, text)
            self.svc.dialog_turn(cid, "yes")

    def assert_not_extracted(self, cid, text):
        before = self.store.get_case(cid)["state"]
        self.assertEqual(self.svc.dialog_turn(cid, text)["type"], "retry")
        self.assertEqual(self.fake.calls, [], text)
        self.assertEqual(self.store.get_case(cid)["state"], before)

    def test_unsure_is_not_overridden(self):
        cid = self.asking()
        for text in ("I don't know", "पता नहीं", "gottilla"):
            self.assert_not_extracted(cid, text)

    def test_pending_value_is_not_overridden(self):
        cid = self.asking('{"value": "service"}')
        self.svc.dialog_turn(cid, "trading")
        self.assert_not_extracted(cid, "hmm maybe")

    def test_rejected_digits_are_not_overridden(self):
        cid = self.asking('{"value": 500000}')
        self.to_field(cid, 1)
        for text in ("5 or 6 lakh", "५ या ६ लाख", "500"):
            self.assert_not_extracted(cid, text)
        self.assertEqual(self.svc.dialog_turn(cid, "five lakh please")["type"], "readback")     # no digits: ask
        cid = self.asking('{"value": 500000}')
        self.to_field(cid, 4)
        self.assert_not_extracted(cid, "12 or 13")

    def test_ai_proposal_stays_labelled_until_confirmed(self):
        cid = self.asking()
        self.svc.dialog_turn(cid, "we weld gates")
        self.assertEqual(self.svc.get_case(cid)["prompt"]["proposed_by"], "ai")         # after a reload
        retry = self.svc.dialog_turn(cid, "hmm maybe")
        self.assertEqual((retry["type"], retry["proposed_by"]), ("retry", "ai"))
        self.assertNotIn("proposed_by", self.svc.dialog_turn(cid, "yes"))
        self.assertNotIn("proposed_by", self.svc.get_case(cid)["prompt"])

    def test_ai_calls_and_proposals_are_audited(self):
        cid = self.asking()
        reply = self.svc.dialog_turn(cid, "we weld gates")
        self.assertEqual(reply["proposed_by"], "ai")
        self.assertEqual(self.store.get_case(cid)["state"]["pending"]["proposed_by"], "ai")
        self.svc.dialog_turn(cid, "yes")
        entries = self.svc.audit_trail(cid)["entries"]
        self.assertEqual([e["detail"] for e in entries if e["action"] == "AI_CALL"],
                         [{"agent": "intake", "source": "lyzr", "reason": None}])
        self.assertEqual([e["detail"].get("proposed_by") for e in entries if e["action"] == "DIALOG_UPDATED"],
                         ["ai", "ai"])
        self.svc.dialog_turn(cid, "5 lakh")
        self.svc.dialog_turn(cid, "yes")
        later = [e["detail"] for e in self.svc.audit_trail(cid)["entries"] if e["action"] == "DIALOG_UPDATED"][2:]
        self.assertTrue(all("proposed_by" not in d for d in later))

    def test_every_call_is_audited_and_no_call_is_not(self):
        self.wire()
        cid = self.profile_case()
        self.asked(cid, "upi_statement", "cafe_assist")
        self.svc.upload_statement(cid, CSV)
        self.svc.build_review(cid)
        self.assertNotIn("AI_CALL", self.actions(cid))
        self.asked(cid, "ai_processing")
        self.svc.build_review(cid)
        self.svc.cafe_open(self.svc.cafe_ticket(cid)["code"], "op1")
        trail = self.svc.audit_trail(cid)
        self.assertEqual([e["detail"]["agent"] for e in trail["entries"] if e["action"] == "AI_CALL"],
                         ["cashflow", "matcher", "cam", "cafe"])
        self.assertTrue(trail["valid"])

    def test_review_stops_calling_after_a_lyzr_error(self):
        self.wire(statuses=[401])
        cid = self.profile_case()
        self.asked(cid, "ai_processing", "upi_statement")
        self.svc.upload_statement(cid, CSV)
        review = self.svc.build_review(cid)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual([(t["source"], t["reason"]) for t in review["agent_trace"]], [("fallback", "lyzr_error")] * 3)
        self.assertTrue(all(review["narration"].values()))
        self.assertEqual(self.actions(cid).count("AI_CALL"), 1)

    def test_matches_only_review_goes_stale(self):
        for change in (lambda: self.svc.set_answer(cid, "loan_needed", 600_000),
                       lambda: (self.svc.set_consent(cid, "upi_statement", True), self.svc.upload_statement(cid, CSV))):
            self.during_call(change)
            cid = self.profile_case()
            self.asked(cid, "ai_processing")
            self.code("conflict", self.svc.build_review, cid)
            self.assertIn("AI_CALL", self.actions(cid))

    def test_stale_cafe_guide_is_replaced(self):
        self.during_call(lambda: (self.svc.set_answer(cid, "loan_needed", 600_000), self.svc.dialog_turn(cid, "yes")))
        cid = self.profile_case()
        self.asked(cid, "ai_processing", "cafe_assist")
        view = self.svc.cafe_open(self.svc.cafe_ticket(cid)["code"], "op1")
        self.assertNotEqual(view["guide"], "All good.")
        self.assertIn("Business type", view["guide"])

    def test_share_expiry_leaves_a_submitted_application_alone(self):
        cid, _ = self.reviewed()
        self.store.consents(cid, self.clock).grant("share_with_lender", "test", ttl_s=60)
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.svc.approve(cid, otp, self.svc.build_review(cid)["packet_hash"])
        self.svc.submit(cid)
        self.clock.now += 61
        self.assertEqual(self.status(cid), "SUBMITTED_SIMULATED")
        self.assertIsNotNone(self.store.get_approval(cid))
        self.assertNotIn("APPROVAL_VOIDED", self.actions(cid))


if __name__ == "__main__":
    unittest.main()
