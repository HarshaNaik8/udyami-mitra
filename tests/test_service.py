import json, os, sqlite3, sys, tempfile, threading, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import dialog
from app.service import CaseService, ServiceError
from app.store import Store, StoreConsents
from msme_credit import cam, matcher
from msme_credit.consent import ConsentError, SCOPES

HEADER = "date,description,amount,type\n"
CSV = HEADER + "\n".join(
    f"2026-{m:02d}-{d:02d},UPI from zzmarker {d},{a},CR" for m in range(1, 7) for d, a in ((3, 30000), (15, 25000), (25, 20000))
) + "\n2026-03-05,LOAN disbursal,200000,CR\n2026-04-02,rent,8000,DR\n"

ANSWERS = ("manufacturing", "5 lakh", "new", "village", "34", "female", "obc", "no")   # Tarun question not asked


class Clock:
    def __init__(self): self.now = 1_800_000_000.0
    def __call__(self): return self.now


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "t.db")
        self.clock = Clock()
        self.store = self.open_store()
        self.svc = CaseService(self.store, clock=self.clock)

    def open_store(self):
        store = Store(self.path); self.addCleanup(store.close); return store

    def code(self, expected, fn, *args):
        with self.assertRaises(ServiceError) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.code, expected, str(ctx.exception))

    def new_case(self, lang="en"):
        return self.svc.create_case(lang)["case_id"]

    def profile_case(self):
        cid = self.new_case()
        for text in ANSWERS:
            self.svc.dialog_turn(cid, text); self.svc.dialog_turn(cid, "yes")
        return cid

    def reviewed(self, *scopes):
        cid = self.profile_case()
        for scope in ("upi_statement", "share_with_lender", *scopes):
            self.svc.set_consent(cid, scope, True)
        self.svc.upload_statement(cid, CSV)
        return cid, self.svc.build_review(cid)

    def approved(self, *scopes):
        cid, review = self.reviewed(*scopes)
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.svc.approve(cid, otp, review["packet_hash"])
        return cid, review

    def status(self, cid):
        return self.svc.get_case(cid)["status"]

    def actions(self, cid):
        return [e["action"] for e in self.svc.audit_trail(cid)["entries"]]

    def change_loan(self, cid, amount=600_000):
        self.svc.set_answer(cid, "loan_needed", amount); self.svc.dialog_turn(cid, "yes")

    def sql(self, statement, *args):
        db = sqlite3.connect(self.path)
        try:
            with db:
                return db.execute(statement, args).fetchall()
        finally:
            db.close()


class Flow(Base):
    def test_happy_path(self):
        made = self.svc.create_case("kn")
        self.assertEqual(set(made), {"case_id", "prompt"})
        self.assertEqual(made["prompt"], dialog.prompt(dialog.new_state("kn")))
        cid = self.new_case()
        self.assertEqual(self.status(cid), "INTAKE")
        cid = self.profile_case()
        self.assertEqual(self.status(cid), "PROFILE_READY")
        self.svc.set_consent(cid, "upi_statement", True)
        analysis = self.svc.upload_statement(cid, CSV)
        self.assertEqual((analysis["months"], analysis["avg_monthly_inflow"]), (6, 75000))
        self.assertTrue(self.svc.get_case(cid)["has_statement"])
        with mock.patch.object(matcher, "assert_all_cited", wraps=matcher.assert_all_cited) as cited:
            review = self.svc.build_review(cid)
        cited.assert_called_once()
        self.assertEqual(self.status(cid), "REVIEWED")
        for key in ("matches", "analysis", "dscr", "risk", "memo", "packet", "packet_hash", "labels"):
            self.assertIn(key, review)
        self.assertIn("SIMULATED", review["labels"])
        mudra = review["matches"][0]
        self.assertEqual((mudra["scheme"], mudra["verdict"], mudra["tier"]), ("MUDRA", "ELIGIBLE", "Kishore"))
        self.assertEqual(mudra["claims"][0]["cites"][0]["rule"], "MUDRA-1")
        self.assertNotIn("gender", review["packet"]["profile"])
        self.assertNotIn("category", review["packet"]["profile"])
        self.assertNotIn("FEMALE", json.dumps(review["packet"]))
        self.assertNotIn("OBC", json.dumps(review["packet"]))
        self.assertAlmostEqual(review["dscr"]["emi"], 18076, delta=1)        # 5 lakh, 18%, 36 months
        json.dumps(review)

        self.svc.set_consent(cid, "share_with_lender", True)
        otp = self.svc.request_otp(cid)
        self.assertEqual((otp["channel"], otp["expires_in"]), ("SIMULATED_SMS", 300))
        self.assertRegex(otp["demo_otp"], r"^\d{6}$")
        self.svc.approve(cid, otp["demo_otp"], review["packet_hash"])
        self.assertEqual(self.status(cid), "APPROVED")
        first = self.svc.submit(cid)
        self.assertEqual((first["status"], first["packet_hash"]), ("SUBMITTED_SIMULATED", review["packet_hash"]))
        self.assertEqual(self.svc.submit(cid), first)
        self.assertEqual(self.actions(cid).count("SUBMITTED"), 1)
        self.assertEqual(self.status(cid), "SUBMITTED_SIMULATED")
        trail = self.svc.audit_trail(cid)
        self.assertTrue(trail["valid"])
        self.assertLessEqual({e["actor"] for e in trail["entries"]}, {f"owner:{cid}", "system"})

    def test_matches_only_without_statement(self):
        cid = self.profile_case()
        review = self.svc.build_review(cid)
        self.assertEqual(review["status"], "MATCHES_ONLY")
        self.assertTrue(review["matches"])
        for key in ("packet", "packet_hash", "analysis", "risk", "memo"):
            self.assertNotIn(key, review)
        self.assertEqual(self.status(cid), "PROFILE_READY")
        self.svc.set_consent(cid, "share_with_lender", True)
        self.code("conflict", self.svc.request_otp, cid)
        self.code("conflict", self.svc.approve, cid, "000000", "0" * 64)
        self.code("forbidden", self.svc.submit, cid)

    def test_review_needs_complete_profile(self):
        self.code("conflict", self.svc.build_review, self.new_case())

    def test_set_answer_only_sets_pending(self):
        cid = self.new_case()
        reply = self.svc.set_answer(cid, "sector", "trading")
        self.assertEqual((reply["type"], reply["field"]), ("readback", "sector"))
        self.assertEqual(self.svc.get_case(cid)["answers"], {})
        self.svc.dialog_turn(cid, reply["options"][0]["label"])
        self.assertEqual(self.svc.get_case(cid)["answers"], {"sector": "trading"})

    def test_bad_inputs(self):
        cid = self.new_case()
        self.code("bad_request", self.svc.create_case, "fr")
        self.code("bad_request", self.svc.dialog_turn, cid, None)
        self.code("bad_request", self.svc.dialog_turn, cid, "x" * 2001)
        self.code("bad_request", self.svc.set_answer, cid, "age", 5)
        self.code("bad_request", self.svc.set_answer, cid, ["age"], 30)
        self.code("bad_request", self.svc.set_consent, cid, "everything", True)
        self.code("bad_request", self.svc.set_consent, cid, "upi_statement", "false")
        for fn in (self.svc.get_case, self.svc.build_review, self.svc.submit, self.svc.audit_trail,
                   self.svc.erase_case, self.svc.request_otp, self.svc.cafe_ticket):
            self.code("not_found", fn, "nope")
            self.code("not_found", fn, None)

    def test_persists_across_store_instances(self):
        cid, review = self.approved()
        self.store.close()
        svc = CaseService(self.open_store(), clock=self.clock)
        case = svc.get_case(cid)
        self.assertEqual(case["status"], "APPROVED")
        self.assertEqual(case["answers"]["loan_needed"], 500_000)
        self.assertTrue(case["consents"]["upi_statement"])
        self.assertTrue(case["has_statement"])
        self.assertTrue(svc.audit_trail(cid)["valid"])
        self.assertEqual(svc.submit(cid)["packet_hash"], review["packet_hash"])

    def test_raw_statement_and_otp_not_persisted(self):
        cid, _ = self.reviewed()
        otp = self.svc.request_otp(cid)["demo_otp"]
        with open(self.path, "rb") as f:
            self.assertNotIn(b"zzmarker", f.read())
        row = self.sql("SELECT salt, otp_hash FROM otps WHERE case_id = ?", cid)[0]
        self.assertNotIn(otp, row)

    def test_threads_keep_audit_chain_valid(self):
        cid = self.new_case()
        errors = []

        def work():
            try:
                for _ in range(10):
                    self.svc.set_consent(cid, "ai_processing", True)
            except Exception as e:                      # surfaced by the assertion below
                errors.append(e)

        threads = [threading.Thread(target=work) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(errors, [])
        self.assertTrue(self.svc.audit_trail(cid)["valid"])
        self.assertEqual(self.actions(cid).count("CONSENT_GRANTED"), 40)


class Statement(Base):
    def test_ai_processing_scope(self):
        self.assertIn("ai_processing", SCOPES)

    def test_needs_consent(self):
        cid = self.profile_case()
        self.code("consent_required", self.svc.upload_statement, cid, CSV)
        self.assertFalse(self.svc.get_case(cid)["has_statement"])
        self.assertIn("CONSENT_DENIED", self.actions(cid))

    def test_store_backed_consents_and_audit(self):
        cid = self.new_case()
        consents = self.store.consents(cid, self.clock)
        with self.assertRaises(ConsentError):
            consents.require("upi_statement")
        consents.grant("upi_statement", "test", ttl_s=10)
        consents.require("upi_statement")
        self.clock.now += 11
        with self.assertRaises(ConsentError):
            consents.require("upi_statement")
        audit = self.store.audit(cid, self.clock)
        audit.add("system", "NOTE", {"a": 1})
        self.assertTrue(audit.verify())

    def test_bad_files(self):
        cid = self.profile_case()
        self.svc.set_consent(cid, "upi_statement", True)
        bad = {
            "empty": "",
            "header only": HEADER,
            "missing column": "date,description,amount\n2026-01-01,x,5\n",
            "short row": HEADER + "2026-01-01,x\n",
            "long row": HEADER + "2026-01-01,x,5,CR,extra\n",
            "open quote": HEADER + '2026-01-01,"x,5,CR\n',
            "non-numeric": HEADER + "2026-01-01,x,five,CR\n",
            "nan": HEADER + "2026-01-01,x,nan,CR\n",
            "inf": HEADER + "2026-01-01,x,inf,CR\n",
            "huge": HEADER + "2026-01-01,x,1e300,CR\n",
            "negative": HEADER + "2026-01-01,x,-5,CR\n",
            "bad month": HEADER + "2026-13-01,x,5,CR\n",
            "bad format": HEADER + "01/01/2026,x,5,CR\n",
            "compact date": HEADER + "20260101,x,5,CR\n",
            "bad type": HEADER + "2026-01-01,x,5,CREDIT\n",
            "too many rows": HEADER + "2026-01-01,x,5,CR\n" * 20_001,
            "not text": None,
        }
        for name, text in bad.items():
            with self.subTest(name):
                self.code("bad_request", self.svc.upload_statement, cid, text)
        self.assertFalse(self.svc.get_case(cid)["has_statement"])
        self.assertEqual(self.svc.upload_statement(cid, "﻿" + HEADER + "2026-01-01,x,5,CR\n" * 20_000)["months"], 1)

    def test_margin(self):
        cid = self.profile_case()
        self.svc.set_consent(cid, "upi_statement", True)
        for margin in (0, 91, 25.0, "25", True, None):
            self.code("bad_request", self.svc.upload_statement, cid, CSV, margin)
        self.assertEqual(self.svc.upload_statement(cid, CSV, 40)["monthly_surplus"], 30_000)


class Otp(Base):
    def setUp(self):
        super().setUp()
        self.cid, review = self.reviewed()
        self.hash = review["packet_hash"]

    def otp(self):
        return self.svc.request_otp(self.cid)["demo_otp"]

    def approve(self, otp):
        return self.svc.approve(self.cid, otp, self.hash)

    @staticmethod
    def wrong(otp):
        return f"{(int(otp) + 1) % 1_000_000:06d}"

    def test_wrong(self):
        otp = self.otp()
        self.code("forbidden", self.approve, self.wrong(otp))
        self.code("bad_request", self.approve, 123456)
        self.assertEqual(self.status(self.cid), "REVIEWED")
        self.approve(otp)

    def test_expired(self):
        otp = self.otp()
        self.clock.now += 300
        self.code("forbidden", self.approve, otp)

    def test_valid_just_before_expiry(self):
        otp = self.otp()
        self.clock.now += 299
        self.approve(otp)

    def test_attempts_limit(self):
        otp = self.otp()
        for _ in range(5):
            self.code("forbidden", self.approve, self.wrong(otp))
        self.code("forbidden", self.approve, otp)

    def test_fifth_attempt_still_allowed(self):
        otp = self.otp()
        for _ in range(4):
            self.code("forbidden", self.approve, self.wrong(otp))
        self.approve(otp)

    def test_single_use(self):
        otp = self.otp()
        self.approve(otp)
        self.code("forbidden", self.approve, otp)

    def test_new_request_invalidates_old(self):
        with mock.patch("app.service.secrets.randbelow", side_effect=[111111, 222222]):
            old, new = self.otp(), self.otp()
        self.code("forbidden", self.approve, old)
        self.approve(new)

    def test_non_demo_never_returns_code(self):
        svc = CaseService(self.store, clock=self.clock, demo_mode=False)
        with mock.patch("app.service.secrets.randbelow", return_value=424242):
            response = svc.request_otp(self.cid)
        self.assertEqual(set(response), {"channel", "expires_in"})
        self.assertNotIn("424242", json.dumps(response) + json.dumps(svc.audit_trail(self.cid)["entries"]))

    def test_needs_share_consent(self):
        otp = self.otp()
        self.svc.set_consent(self.cid, "share_with_lender", False)
        self.code("consent_required", self.approve, otp)

    def test_stale_packet_hash(self):
        self.change_loan(self.cid)
        self.code("conflict", self.approve, "000000")               # no current review
        new = self.svc.build_review(self.cid)["packet_hash"]
        self.assertNotEqual(new, self.hash)
        otp = self.otp()
        self.code("conflict", self.approve, otp)
        self.svc.approve(self.cid, otp, new)                         # the stale try did not burn the code


class Invalidation(Base):
    def assert_voided(self, cid, status="PROFILE_READY"):
        self.assertEqual(self.status(cid), status)
        self.assertIn("APPROVAL_VOIDED", self.actions(cid))
        self.code("forbidden", self.svc.submit, cid)

    def test_answer_change(self):
        cid, _ = self.approved()
        self.change_loan(cid)
        self.assert_voided(cid)
        self.svc.build_review(cid)
        self.code("forbidden", self.svc.submit, cid)

    def test_pending_correction(self):
        cid, _ = self.approved()
        self.svc.set_answer(cid, "gender", "MALE")
        self.assert_voided(cid, "INTAKE")

    def test_new_statement_or_margin(self):
        cid, _ = self.approved()
        self.svc.upload_statement(cid, CSV, 30)
        self.assert_voided(cid)

    def test_rebuilding_unchanged_review_keeps_approval(self):
        cid, review = self.approved()
        self.assertEqual(self.svc.build_review(cid)["packet_hash"], review["packet_hash"])
        self.assertEqual(self.status(cid), "APPROVED")

    def test_unchanged_dialog_turn_keeps_approval(self):
        cid, _ = self.approved()
        self.assertEqual(self.svc.dialog_turn(cid, "hello")["type"], "done")
        self.assertEqual(self.status(cid), "APPROVED")

    def test_submit_needs_share_consent(self):
        cid, _ = self.approved()
        self.svc.set_consent(cid, "share_with_lender", False)
        self.code("consent_required", self.svc.submit, cid)

    def test_revoke_upi_deletes_data(self):
        cid, _ = self.approved()
        self.svc.set_consent(cid, "upi_statement", False)
        self.assertFalse(self.svc.get_case(cid)["has_statement"])
        self.assertEqual(self.sql("SELECT analysis, review FROM cases WHERE case_id = ?", cid), [(None, None)])
        self.assertEqual(self.sql("SELECT * FROM approvals WHERE case_id = ?", cid), [])
        self.assert_voided(cid)
        self.assertEqual(self.svc.build_review(cid)["status"], "MATCHES_ONLY")

    def test_expired_upi_consent_deletes_data(self):
        cid, _ = self.approved()
        self.clock.now += 86_400 + 1
        self.svc.set_consent(cid, "share_with_lender", True)
        self.assertFalse(self.svc.get_case(cid)["has_statement"])
        self.code("forbidden", self.svc.submit, cid)
        self.assertEqual(self.svc.build_review(cid)["status"], "MATCHES_ONLY")

    def test_immutable_after_submission(self):
        cid, review = self.approved()
        self.svc.submit(cid)
        self.code("conflict", self.svc.dialog_turn, cid, "yes")
        self.code("conflict", self.svc.set_answer, cid, "age", 40)
        self.code("conflict", self.svc.upload_statement, cid, CSV)
        self.code("conflict", self.svc.request_otp, cid)
        self.code("conflict", self.svc.approve, cid, "000000", review["packet_hash"])
        self.assertEqual(self.svc.build_review(cid), review)
        self.svc.set_consent(cid, "upi_statement", False)
        self.assertEqual(self.status(cid), "SUBMITTED_SIMULATED")
        self.assertFalse(self.svc.get_case(cid)["has_statement"])
        self.code("conflict", self.svc.build_review, cid)


class Cafe(Base):
    def ticket(self):
        cid, review = self.approved("cafe_assist")
        return cid, review, self.svc.cafe_ticket(cid)

    def test_needs_consent_and_profile(self):
        cid = self.profile_case()
        self.code("consent_required", self.svc.cafe_ticket, cid)
        fresh = self.new_case()
        self.svc.set_consent(fresh, "cafe_assist", True)
        self.code("conflict", self.svc.cafe_ticket, fresh)

    def test_minimal_view(self):
        cid, review, ticket = self.ticket()
        self.assertEqual(set(ticket), {"code", "expires_in", "qr_text"})
        self.assertRegex(ticket["code"], r"^[A-HJKMNP-Z2-9]{8}$")
        self.assertEqual(ticket["expires_in"], 86_400)
        view = self.svc.cafe_open(ticket["code"], "op1")
        self.assertEqual(set(view), {"application_id", "requested_amount", "sector", "document_checklist",
                                     "steps", "operator_can_approve", "guide", "guide_source"})
        self.assertEqual(view["guide_source"], "fallback")
        self.assertEqual((view["requested_amount"], view["sector"]), (500_000, "manufacturing"))
        self.assertEqual(view["document_checklist"], cam.DOC_CHECKLIST)
        self.assertEqual(view["steps"], [{"step": s, "status": "PENDING"} for s in ("ekyc", "attest_documents", "portal_upload")])
        self.assertIs(view["operator_can_approve"], False)
        shown = json.dumps(view) + json.dumps(ticket)
        for secret in ("FEMALE", "OBC", "75000", review["packet_hash"], cid):
            self.assertNotIn(secret, shown)
        self.assertNotIn(ticket["code"].encode(), open_bytes(self.path))

    def test_steps_in_order_never_approve_or_submit(self):
        cid, review = self.reviewed("cafe_assist")
        code = self.svc.cafe_ticket(cid)["code"]
        self.code("conflict", self.svc.cafe_step, code, "op1", "portal_upload")
        self.code("bad_request", self.svc.cafe_step, code, "op1", "approve")
        self.code("bad_request", self.svc.cafe_step, code, "op1", "submit")
        for step in ("ekyc", "attest_documents", "portal_upload", "portal_upload"):
            view = self.svc.cafe_step(code, "op1", step)
        self.assertEqual({s["status"] for s in view["steps"]}, {"DONE_SIMULATED"})
        self.assertEqual(self.status(cid), "REVIEWED")
        self.code("forbidden", self.svc.submit, cid)
        actions = self.actions(cid)
        self.assertEqual(actions.count("CAFE_STEP"), 3)
        self.assertNotIn("APPLICATION_APPROVED", actions)
        self.assertIn("cafe:op1", {e["actor"] for e in self.svc.audit_trail(cid)["entries"]})
        # a café code is not an owner credential
        self.code("not_found", self.svc.approve, code, "000000", review["packet_hash"])
        self.code("bad_request", self.svc.cafe_open, code, "op 1; drop")

    def test_unknown_expired_revoked_replaced(self):
        cid, _, ticket = self.ticket()
        self.code("not_found", self.svc.cafe_open, "AAAAAAAA", "op1")
        self.code("not_found", self.svc.cafe_open, None, "op1")
        self.code("not_found", self.svc.cafe_open, "\ud800", "op1")           # lone surrogate from JSON
        self.svc.cafe_open(ticket["code"].lower(), "op1")
        second = self.svc.cafe_ticket(cid)
        self.code("not_found", self.svc.cafe_open, ticket["code"], "op1")
        self.svc.set_consent(cid, "cafe_assist", False)
        self.code("not_found", self.svc.cafe_open, second["code"], "op1")
        self.svc.set_consent(cid, "cafe_assist", True)
        self.code("not_found", self.svc.cafe_step, second["code"], "op1", "ekyc")
        third = self.svc.cafe_ticket(cid)
        self.clock.now += 86_400
        self.code("forbidden", self.svc.cafe_open, third["code"], "op1")


def open_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class CafeStepsReset(Base):
    def stepped(self):
        cid = self.profile_case()
        for scope in ("cafe_assist", "upi_statement"):
            self.svc.set_consent(cid, scope, True)
        self.svc.upload_statement(cid, CSV)
        code = self.svc.cafe_ticket(cid)["code"]
        self.svc.cafe_step(code, "op1", "ekyc")
        return cid, code

    def done(self, code):
        return [s["status"] != "PENDING" for s in self.svc.cafe_open(code, "op1")["steps"]]

    def test_a_confirmed_new_answer_resets_the_steps(self):
        cid, code = self.stepped()
        self.svc.set_answer(cid, "loan_needed", 600_000)
        self.assertEqual(self.done(code), [True, False, False])        # only proposed so far
        self.svc.dialog_turn(cid, "yes")
        self.assertEqual(self.done(code), [False, False, False])

    def test_a_different_statement_resets_the_steps(self):
        cid, code = self.stepped()
        self.svc.upload_statement(cid, CSV)                            # the same statement again
        self.assertEqual(self.done(code), [True, False, False])
        self.svc.upload_statement(cid, CSV, margin_pct=40)
        self.assertEqual(self.done(code), [False, False, False])

    def test_deleting_the_statement_resets_the_steps(self):
        cid, code = self.stepped()
        self.svc.set_consent(cid, "upi_statement", False)
        self.assertEqual(self.done(code), [False, False, False])


class FixRound1(Base):
    def test_failed_commit_rolls_back(self):
        cid = self.new_case()
        self.store._db.execute("PRAGMA busy_timeout = 0")        # fail at once instead of waiting
        reader = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM cases").fetchall()          # shared lock: the writer cannot commit
        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
            self.svc.set_consent(cid, "upi_statement", True)
        reader.execute("COMMIT")
        self.assertFalse(self.store._db.in_transaction)
        self.assertFalse(self.svc.get_case(cid)["consents"]["upi_statement"])
        self.assertTrue(self.svc.set_consent(cid, "upi_statement", True)["consents"]["upi_statement"])
        self.assertTrue(self.svc.audit_trail(cid)["valid"])

    def test_rollback_guarded_when_transaction_already_gone(self):
        with self.assertRaises(KeyError):                         # not "no transaction is active"
            with self.store.transaction():
                self.store._db.execute("ROLLBACK")                # as sqlite itself does on some errors
                raise KeyError("original")

    def wrong_guesses(self, cid, review, otp, n):
        wrong = f"{(int(otp) + 1) % 1_000_000:06d}"
        for _ in range(n):
            self.code("forbidden", self.svc.approve, cid, wrong, review["packet_hash"])

    def test_issuance_limit_per_rolling_hour(self):
        cid, _ = self.reviewed()
        self.svc.request_otp(cid)
        self.clock.now += 600
        for _ in range(4):
            self.svc.request_otp(cid)
        self.code("forbidden", self.svc.request_otp, cid)
        self.clock.now += 2999                                    # 3599 s after the first
        self.code("forbidden", self.svc.request_otp, cid)
        self.clock.now += 1
        self.svc.request_otp(cid)                                 # only the first has aged out
        self.code("forbidden", self.svc.request_otp, cid)

    def test_failures_accumulate_across_reissues_and_restarts(self):
        cid, review = self.reviewed()
        for _ in range(2):
            self.wrong_guesses(cid, review, self.svc.request_otp(cid)["demo_otp"], 5)
        self.store.close()
        self.store = self.open_store()
        self.svc = CaseService(self.store, clock=self.clock)
        self.code("forbidden", self.svc.request_otp, cid)
        self.clock.now += 3600
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.svc.approve(cid, otp, review["packet_hash"])

    def test_tenth_failure_blocks_a_live_code(self):
        cid, review = self.reviewed()
        for n in (5, 4):
            self.wrong_guesses(cid, review, self.svc.request_otp(cid)["demo_otp"], n)
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.wrong_guesses(cid, review, otp, 1)
        self.code("forbidden", self.svc.approve, cid, otp, review["packet_hash"])

    def test_successful_approval_clears_failures(self):
        cid, review = self.reviewed()
        self.wrong_guesses(cid, review, self.svc.request_otp(cid)["demo_otp"], 5)
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.wrong_guesses(cid, review, otp, 4)
        self.svc.approve(cid, otp, review["packet_hash"])
        self.wrong_guesses(cid, review, self.svc.request_otp(cid)["demo_otp"], 5)
        self.svc.approve(cid, self.svc.request_otp(cid)["demo_otp"], review["packet_hash"])

    def test_revoking_share_voids_approval(self):
        cid, review = self.approved()
        self.svc.set_consent(cid, "share_with_lender", False)
        self.assertEqual(self.status(cid), "REVIEWED")
        self.assertIn("APPROVAL_VOIDED", self.actions(cid))
        self.svc.set_consent(cid, "share_with_lender", True)
        self.code("forbidden", self.svc.submit, cid)
        self.assertEqual(self.svc.build_review(cid), review)

    def test_revoking_share_voids_live_otp(self):
        cid, review = self.reviewed()
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.svc.set_consent(cid, "share_with_lender", False)
        self.svc.set_consent(cid, "share_with_lender", True)
        self.code("forbidden", self.svc.approve, cid, otp, review["packet_hash"])

    def test_revoking_share_after_submission_keeps_status(self):
        cid, _ = self.approved()
        result = self.svc.submit(cid)
        self.svc.set_consent(cid, "share_with_lender", False)
        self.assertEqual(self.status(cid), "SUBMITTED_SIMULATED")
        self.assertEqual(self.svc.submit(cid), result)

    def test_ticket_does_not_outlive_consent(self):
        cid = self.profile_case()
        self.svc.set_consent(cid, "cafe_assist", True)
        self.clock.now += 86_400 - 100
        ticket = self.svc.cafe_ticket(cid)
        self.assertEqual(ticket["expires_in"], 100)
        self.clock.now += 99
        self.svc.cafe_open(ticket["code"], "op1")
        self.svc.set_consent(cid, "cafe_assist", True)            # renewed before it lapsed
        self.clock.now += 1
        self.code("forbidden", self.svc.cafe_open, ticket["code"], "op1")
        self.code("forbidden", self.svc.cafe_step, ticket["code"], "op1", "ekyc")

    def test_regrant_does_not_revive_old_code(self):
        cid = self.profile_case()
        self.store.consents(cid, self.clock).grant("cafe_assist", "test", ttl_s=60)
        ticket = self.svc.cafe_ticket(cid)
        self.clock.now += 61
        self.svc.set_consent(cid, "cafe_assist", True)
        self.code("forbidden", self.svc.cafe_open, ticket["code"], "op1")

    def test_malformed_case_id(self):
        calls = [(self.svc.get_case,), (self.svc.audit_trail,), (self.svc.erase_case,), (self.svc.build_review,),
                 (self.svc.request_otp,), (self.svc.submit,), (self.svc.cafe_ticket,),
                 (self.svc.dialog_turn, "yes"), (self.svc.set_answer, "age", 30),
                 (self.svc.set_consent, "upi_statement", True), (self.svc.upload_statement, CSV),
                 (self.svc.approve, "000000", "0" * 64)]
        for bad in ("\ud800", "a" * 31 + "\udfff", "x\x00y"):
            for fn, *args in calls:
                with self.subTest(fn=fn.__name__, bad=ascii(bad)):
                    self.code("not_found", fn, bad, *args)


class FollowUps(Base):
    def test_cafe_consent_lapsing_mid_request(self):
        cid = self.profile_case()
        self.store.consents(cid, self.clock).grant("cafe_assist", "test", ttl_s=10)
        require = StoreConsents.require

        def lapse_after(consents, scope, now=None):
            grant = require(consents, scope, now)
            self.clock.now += 10                          # expires between this read and the next
            return grant

        with mock.patch.object(StoreConsents, "require", lapse_after):
            self.code("consent_required", self.svc.cafe_ticket, cid)
        self.assertEqual(self.sql("SELECT * FROM tickets WHERE case_id = ?", cid), [])

    def test_expired_share_consent_voids_approval(self):
        cid, review = self.reviewed()
        self.store.consents(cid, self.clock).grant("share_with_lender", "test", ttl_s=60)
        self.svc.approve(cid, self.svc.request_otp(cid)["demo_otp"], review["packet_hash"])
        self.clock.now += 61
        self.svc.set_consent(cid, "share_with_lender", True)    # first access after the lapse is the re-grant
        self.assertTrue(self.svc.get_case(cid)["has_statement"])
        self.assertEqual(self.status(cid), "REVIEWED")
        self.assertIn("APPROVAL_VOIDED", self.actions(cid))
        self.code("forbidden", self.svc.submit, cid)

    def test_lapsed_share_consent_without_approval_keeps_live_otp(self):
        cid, review = self.reviewed()
        otp = self.svc.request_otp(cid)["demo_otp"]
        self.svc.get_case(cid)
        self.assertNotIn("APPROVAL_VOIDED", self.actions(cid))
        self.svc.approve(cid, otp, review["packet_hash"])


class AuditAndErase(Base):
    def test_tampered_row_detected(self):
        edits = ("UPDATE audit SET actor = 'system'", "UPDATE audit SET action = 'X'", "UPDATE audit SET detail = '{}x'",
                 "UPDATE audit SET detail = '{\"a\":1}'", "UPDATE audit SET ts = ts + 1", "UPDATE audit SET prev = 'x'",
                 "UPDATE audit SET hash = 'x'")
        for edit in edits:
            with self.subTest(edit):
                cid = self.new_case()
                self.svc.set_consent(cid, "upi_statement", True)
                self.svc.set_consent(cid, "upi_statement", False)
                self.assertTrue(self.svc.audit_trail(cid)["valid"])
                first = "(SELECT MIN(seq) FROM audit WHERE case_id = ?)"
                self.sql(f"{edit} WHERE seq = {first}", cid)
                self.assertFalse(self.svc.audit_trail(cid)["valid"])
                self.assertFalse(self.store.audit(cid, self.clock).verify())

    def test_deleted_row_detected(self):
        cid = self.profile_case()
        self.sql("DELETE FROM audit WHERE seq = (SELECT MIN(seq) + 1 FROM audit WHERE case_id = ?)", cid)
        self.assertFalse(self.svc.audit_trail(cid)["valid"])

    def test_erase(self):
        cid, _ = self.approved("cafe_assist")
        keep = self.profile_case()
        code = self.svc.cafe_ticket(cid)["code"]
        self.svc.request_otp(cid)
        self.store.idem_put("scope", "key", cid, "body", 200, {"x": 1}, self.clock())
        self.assertEqual(self.store.idem_get("scope", "key"), {"body_hash": "body", "status": 200, "response": {"x": 1}})
        self.assertEqual(self.svc.erase_case(cid), {"case_id": cid, "erased": True})
        for table in ("cases", "consents", "otps", "otp_events", "approvals", "tickets", "idempotency"):
            self.assertEqual(self.sql(f"SELECT * FROM {table} WHERE case_id = ?", cid), [], table)
        trail = self.svc.audit_trail(cid)
        self.assertEqual([(e["action"], e["detail"]) for e in trail["entries"]], [("CASE_ERASED", {})])
        self.assertTrue(trail["valid"])
        self.code("not_found", self.svc.get_case, cid)
        self.code("not_found", self.svc.cafe_open, code, "op1")
        self.code("not_found", self.svc.erase_case, cid)
        self.assertEqual(self.status(keep), "PROFILE_READY")


if __name__ == "__main__":
    unittest.main()
