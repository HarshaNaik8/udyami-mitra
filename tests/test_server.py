import hashlib, http.client, io, json, os, socket, sys, tempfile, threading, types, unittest, urllib.error, urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import __main__ as entry
from app.agents import AgentHub
from app.server import HttpError, allowed_hosts, make_server
from app.service import CaseService
from app.store import Store
from test_service import ANSWERS, CSV, Clock

ROOT = Path(__file__).resolve().parent.parent
PIN = "48291537"
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; object-src 'none'; "
       "frame-ancestors 'none'")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.web = self.tmp / "web"; self.web.mkdir()
        (self.web / "index.html").write_text("<!doctype html><title>home</title>")
        (self.web / "app.js").write_text("// js")
        (self.tmp / "secret.txt").write_text("TOPSECRET")
        self.db = str(self.tmp / "t.db")
        self.store = Store(self.db); self.addCleanup(self.store.close)
        self.clock = Clock()
        self.svc = CaseService(self.store, clock=self.clock)
        self.server = make_server(self.svc, "127.0.0.1", 0, PIN, web_root=self.web)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)             # cleanups run last-in, first-out
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def call(self, method, path, body=None, token=None, key=None, raw=None, content_type="application/json"):
        """(status, parsed JSON or bytes, headers)."""
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if key:
            headers["Idempotency-Key"] = key
        if body is not None:
            raw = json.dumps(body).encode()
        if raw is not None:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=raw, headers=headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                status, data, got = response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            with error:
                status, data, got = error.code, error.read(), error.headers
        if got.get("Content-Type", "").startswith("application/json"):
            data = json.loads(data)
        return status, data, got

    def ok(self, method, path, body=None, token=None, **kw):
        status, data, _ = self.call(method, path, body, token, **kw)
        self.assertEqual(status, 200, f"{method} {path}: {data}")
        return data

    def new_case(self, lang="en"):
        made = self.ok("POST", "/api/cases", {"lang": lang})
        return made["case_id"], made["owner_token"]

    def profile_case(self):
        cid, token = self.new_case()
        for text in ANSWERS:
            self.ok("POST", f"/api/cases/{cid}/dialog", {"text": text}, token)
            self.ok("POST", f"/api/cases/{cid}/dialog", {"text": "yes"}, token)
        return cid, token

    def consent(self, cid, token, scope, granted=True, **kw):
        return self.ok("POST", f"/api/cases/{cid}/consent", {"scope": scope, "granted": granted}, token, **kw)

    def reviewed(self):
        cid, token = self.profile_case()
        for scope in ("upi_statement", "share_with_lender", "cafe_assist"):
            self.consent(cid, token, scope)
        self.ok("POST", f"/api/cases/{cid}/statement", {"csv": CSV}, token)
        return cid, token, self.ok("GET", f"/api/cases/{cid}/review", token=token)

    def operator(self, operator_id="op1"):
        return self.ok("POST", "/api/cafe/login", {"operator_id": operator_id, "pin": PIN})["operator_token"]

    def sql(self, statement, *args):
        with self.store.transaction():
            return [tuple(r) for r in self.store._all(statement, *args)]


class Flow(Base):
    def test_full_flow_to_submission_with_no_secrets_in_logs(self):
        out, err = io.StringIO(), io.StringIO()
        with self.assertLogs("app.server", "INFO") as logs, redirect_stdout(out), redirect_stderr(err):
            cid, token, review = self.reviewed()
            base = f"/api/cases/{cid}"
            self.assertEqual(self.ok("GET", base, token=token)["status"], "REVIEWED")
            self.assertEqual(self.ok("POST", f"{base}/review", {}, token)["packet_hash"], review["packet_hash"])
            otp = self.ok("POST", f"{base}/otp", token=token)["demo_otp"]
            approved = self.ok("POST", f"{base}/approve", {"otp": otp, "packet_hash": review["packet_hash"]}, token)
            self.assertEqual(approved["status"], "APPROVED")
            self.assertEqual(self.ok("POST", f"{base}/submit", token=token)["status"], "SUBMITTED_SIMULATED")

            ticket = self.ok("POST", f"{base}/cafe-ticket", token=token)
            operator = self.operator()
            view = self.ok("GET", f"/api/cafe/tickets/{ticket['code']}", token=operator)
            self.assertFalse(view["operator_can_approve"])
            self.assertIn("guide", view)
            stepped = self.ok("POST", f"/api/cafe/tickets/{ticket['code']}/step", {"step": "ekyc"}, operator)
            self.assertEqual(stepped["steps"][0]["status"], "DONE_SIMULATED")

            trail = self.ok("GET", f"{base}/audit", token=token)
            self.assertTrue(trail["valid"])
            self.assertIn("cafe:op1", {e["actor"] for e in trail["entries"]})
            self.assertEqual(self.ok("DELETE", base, token=token), {"case_id": cid, "erased": True})
        logged = "\n".join(logs.output) + out.getvalue() + err.getvalue()
        for secret in (cid, token, operator, otp, ticket["code"], PIN, "zzmarker", "manufacturing"):
            self.assertNotIn(secret, logged)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        self.assertEqual(self.call("GET", base, token=token)[0], 401)         # erasing also revokes the token
        self.assertEqual(self.sql("SELECT * FROM tokens WHERE case_id = ?", cid), [])

    def test_answer_and_health_and_sample(self):
        cid, token = self.new_case("hi")
        reply = self.ok("POST", f"/api/cases/{cid}/answer", {"field": "sector", "value": "manufacturing"}, token)
        self.assertEqual(reply["type"], "readback")
        self.assertEqual(self.ok("GET", "/api/health"), {"ok": True, "demo_mode": True, "lyzr_configured": False})
        self.svc.agents = AgentHub.from_env({"LYZR_API_KEY": "sk-secret-zz", "LYZR_AGENT_INTAKE": "agent-zz"})
        health = self.ok("GET", "/api/health")
        self.assertTrue(health["lyzr_configured"])
        self.assertNotIn("zz", json.dumps(health))
        sample = self.ok("GET", "/api/sample-statement")["csv"]
        self.assertTrue(sample.startswith("date,description,amount,type\n"))
        self.consent(cid, token, "upi_statement")
        analysis = self.ok("POST", f"/api/cases/{cid}/statement", {"csv": sample, "margin_pct": 25}, token)
        self.assertGreaterEqual(analysis["months"], 8)
        self.assertGreater(analysis["excluded_non_business_credits"], 0)

    def test_tokens_are_stored_hashed(self):
        cid, token = self.new_case()
        operator = self.operator()
        rows = self.sql("SELECT token_hash, role, case_id FROM tokens")
        self.assertIn((hashlib.sha256(token.encode()).hexdigest(), "owner", cid), rows)
        dump = Path(self.db).read_bytes()
        for secret in (token, operator):
            self.assertNotIn(secret.encode(), dump)

    def test_qr_svg_is_null_without_segno_and_set_with_it(self):
        cid, token = self.profile_case()
        self.consent(cid, token, "cafe_assist")
        with mock.patch.dict(sys.modules, {"segno": None}):
            self.assertIsNone(self.ok("POST", f"/api/cases/{cid}/cafe-ticket", token=token)["qr_svg"])

        class Code:
            def __init__(self, text): self.text = text
            def save(self, buffer, kind, **kw): buffer.write(f"<svg data='{kind}:{self.text}'/>".encode())

        with mock.patch.dict(sys.modules, {"segno": types.SimpleNamespace(make=Code)}):
            ticket = self.ok("POST", f"/api/cases/{cid}/cafe-ticket", token=token)
        self.assertEqual(ticket["qr_svg"], f"<svg data='svg:{ticket['qr_text']}'/>")


class Auth(Base):
    CASE_ROUTES = (("GET", ""), ("DELETE", ""), ("POST", "/dialog"), ("POST", "/answer"), ("POST", "/consent"),
                   ("POST", "/statement"), ("GET", "/review"), ("POST", "/review"), ("POST", "/otp"),
                   ("POST", "/approve"), ("POST", "/submit"), ("POST", "/cafe-ticket"), ("GET", "/audit"))

    def test_every_case_route_needs_that_cases_token(self):
        cid, token = self.new_case()
        other_cid, other = self.new_case()
        operator = self.operator()
        for method, suffix in self.CASE_ROUTES:
            path = f"/api/cases/{cid}{suffix}"
            with self.subTest(method=method, suffix=suffix):
                status, data, headers = self.call(method, path)
                self.assertEqual((status, data["error"]), (401, "unauthorized"))
                self.assertEqual(headers["WWW-Authenticate"], "Bearer")
                self.assertEqual(self.call(method, path, token="nonsense")[0], 401)
                self.assertEqual(self.call(method, path, token=other)[0], 403)
                self.assertEqual(self.call(method, path, token=operator)[0], 403)
        self.assertEqual(self.ok("GET", f"/api/cases/{cid}", token=token)["case_id"], cid)
        self.assertEqual(self.call("GET", "/api/cases/" + "0" * 32, token=other)[0], 403)

    def test_owner_token_cannot_act_as_operator(self):
        _, token = self.new_case()
        for method, path in (("GET", "/api/cafe/tickets/ABCDEFGH"), ("POST", "/api/cafe/tickets/ABCDEFGH/step")):
            self.assertEqual(self.call(method, path)[0], 401)
            self.assertEqual(self.call(method, path, token=token)[0], 403)
        self.assertEqual(self.call("GET", "/api/cafe/tickets/ABCDEFGH", token=self.operator())[0], 404)

    def test_operator_token_lasts_eight_hours(self):
        operator = self.operator()
        self.clock.now += 8 * 3600 - 1
        self.assertEqual(self.call("GET", "/api/cafe/tickets/ABCDEFGH", token=operator)[0], 404)
        self.clock.now += 1
        self.assertEqual(self.call("GET", "/api/cafe/tickets/ABCDEFGH", token=operator)[0], 401)

    def test_pin_rate_limit(self):
        def login(pin):
            return self.call("POST", "/api/cafe/login", {"operator_id": "op1", "pin": pin})[0]

        self.assertEqual([login("000000") for _ in range(5)], [401] * 5)
        self.assertEqual(login("000000"), 429)
        self.assertEqual(login(PIN), 429)                     # even the right PIN waits
        self.clock.now += 299
        self.assertEqual(login(PIN), 429)
        self.clock.now += 2
        self.assertEqual(login(PIN), 200)

    def test_parallel_pin_guesses_do_not_beat_the_limit(self):
        statuses = []
        threads = [threading.Thread(target=lambda: statuses.append(
            self.call("POST", "/api/cafe/login", {"operator_id": "op1", "pin": "000000"})[0])) for _ in range(12)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sorted(statuses), [401] * 5 + [429] * 7)

    def test_bad_login_input(self):
        for body in ({}, {"operator_id": "op 1", "pin": PIN}, {"operator_id": "op1", "pin": 48291537},
                     {"operator_id": ["x"], "pin": PIN}):
            with self.subTest(body):
                self.assertEqual(self.call("POST", "/api/cafe/login", body)[0], 400)
        self.assertEqual(self.call("POST", "/api/cafe/login", {"operator_id": "op1", "pin": "४८२९१५३७"})[0], 401)


class Errors(Base):
    def test_service_codes_map_to_statuses(self):
        cid, token = self.new_case()
        base = f"/api/cases/{cid}"
        cases = ((400, "bad_request", "POST", f"{base}/consent", {"scope": "nope", "granted": True}),
                 (400, "bad_request", "POST", f"{base}/answer", {"field": ["x"], "value": {}}),
                 (400, "bad_request", "POST", f"{base}/dialog", {}),
                 (400, "bad_request", "POST", "/api/cases", {"lang": ["en"]}),
                 (403, "consent_required", "POST", f"{base}/statement", {"csv": CSV}),
                 (409, "conflict", "POST", f"{base}/otp", {}))
        for status, code, method, path, body in cases:
            with self.subTest(path=path, body=body):
                got, data, _ = self.call(method, path, body, token)
                self.assertEqual((got, data["error"]), (status, code), data)
        cid, token, review = self.reviewed()
        self.ok("POST", f"/api/cases/{cid}/otp", token=token)
        got, data, _ = self.call("POST", f"/api/cases/{cid}/approve",
                                 {"otp": "x", "packet_hash": review["packet_hash"]}, token)
        self.assertEqual((got, data["error"]), (403, "forbidden"))

    def test_unknown_routes_and_methods(self):
        for method, path, status in (("GET", "/api/nope", 404), ("GET", "/api", 404), ("POST", "/api/health", 405),
                                     ("DELETE", "/api/cases", 405), ("PUT", "/api/cases", 501),
                                     ("POST", "/index.html", 405)):
            with self.subTest(method=method, path=path):
                got, data, headers = self.call(method, path)
                self.assertEqual(got, status)
                self.assertIn("error", data)
                self.assertEqual(headers["Content-Security-Policy"], CSP)

    def test_invalid_json(self):
        for raw in (b"{", b"[1]", b'"text"', b"\xff\xfe", b'{"lang": NaN}', b'{"lang": "\\ud800"}',
                    b"[" * 100_000, b'{"lang": ' + b"9" * 5000 + b"}"):
            with self.subTest(raw=raw[:20]):
                status, data, _ = self.call("POST", "/api/cases", raw=raw)
                self.assertEqual((status, data["error"]), (400, "bad_request"))

    def test_body_over_one_mebibyte(self):
        for size in ((1 << 20) + 1, 3 << 20):
            status, data, headers = self.call("POST", "/api/cases", raw=b" " * size)
            self.assertEqual((status, data["error"]), (413, "too_large"))
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        body = b'{"lang":"en"}'
        self.assertEqual(self.call("POST", "/api/cases", raw=body + b" " * ((1 << 20) - len(body)))[0], 200)

    def test_bad_content_length(self):
        for headers in ({"Content-Length": "abc"}, {"Content-Length": "-1"}, {"Transfer-Encoding": "chunked"}):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            self.addCleanup(conn.close)
            conn.putrequest("POST", "/api/cases")
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 400, headers)
            response.read()

    def test_unexpected_error_is_generic(self):
        cid, token = self.new_case()
        with mock.patch.object(self.svc, "get_case", side_effect=RuntimeError(f"zzleak {token}")), \
                self.assertLogs("app.server", "ERROR") as logs:
            status, data, _ = self.call("GET", f"/api/cases/{cid}", token=token)
        self.assertEqual((status, data), (500, {"error": "internal", "message": "something went wrong"}))
        self.assertNotIn("zzleak", "\n".join(logs.output))
        self.assertNotIn(token, "\n".join(logs.output))


class Idempotency(Base):
    def test_replay_does_not_execute_again(self):
        cid, token = self.new_case()
        path, body = f"/api/cases/{cid}/dialog", {"text": "manufacturing"}
        first = self.ok("POST", path, body, token, key="k1")
        entries = len(self.svc.audit_trail(cid)["entries"])
        with mock.patch.object(self.svc, "dialog_turn", side_effect=AssertionError("executed twice")):
            self.assertEqual(self.ok("POST", path, body, token, key="k1"), first)
        self.assertEqual(len(self.svc.audit_trail(cid)["entries"]), entries)

    def test_statement_review_and_approve_replay(self):
        cid, token = self.profile_case()
        base = f"/api/cases/{cid}"
        for scope in ("upi_statement", "share_with_lender"):
            self.consent(cid, token, scope)
        analysis = self.ok("POST", f"{base}/statement", {"csv": CSV}, token, key="s1")
        review = self.ok("POST", f"{base}/review", {}, token, key="r1")
        body = {"otp": self.ok("POST", f"{base}/otp", token=token)["demo_otp"], "packet_hash": review["packet_hash"]}
        approved = self.ok("POST", f"{base}/approve", body, token, key="a1")
        boom = AssertionError("executed twice")
        with mock.patch.object(self.svc, "upload_statement", side_effect=boom), \
                mock.patch.object(self.svc, "build_review", side_effect=boom), \
                mock.patch.object(self.svc, "approve", side_effect=boom):
            self.assertEqual(self.ok("POST", f"{base}/statement", {"csv": CSV}, token, key="s1"), analysis)
            self.assertEqual(self.ok("POST", f"{base}/review", {}, token, key="r1"), review)
            self.assertEqual(self.ok("POST", f"{base}/approve", body, token, key="a1"), approved)

    def test_same_key_different_body_conflicts(self):
        cid, token = self.new_case()
        self.consent(cid, token, "ai_processing", key="k1")
        status, data, _ = self.call("POST", f"/api/cases/{cid}/consent",
                                    {"scope": "ai_processing", "granted": False}, token, "k1")
        self.assertEqual((status, data["error"]), (409, "conflict"))
        self.assertTrue(self.ok("GET", f"/api/cases/{cid}", token=token)["consents"]["ai_processing"])

    def test_key_is_scoped_to_token_and_path(self):
        a, token_a = self.new_case()
        b, token_b = self.new_case()
        self.consent(a, token_a, "ai_processing", key="k1")
        self.assertEqual(self.consent(b, token_b, "ai_processing", key="k1")["case_id"], b)
        self.ok("POST", f"/api/cases/{a}/dialog", {"text": "manufacturing"}, token_a, key="k1")
        self.assertEqual(self.call("POST", f"/api/cases/{a}/consent",
                                   {"scope": "ai_processing", "granted": True}, token_b, "k1")[0], 403)

    def test_errors_are_not_stored(self):
        cid, token = self.new_case()
        path = f"/api/cases/{cid}/statement"
        self.assertEqual(self.call("POST", path, {"csv": CSV}, token, "k1")[0], 403)
        self.consent(cid, token, "upi_statement")
        self.assertEqual(self.ok("POST", path, {"csv": CSV}, token, key="k1")["months"], 6)

    def test_otp_and_cafe_ticket_responses_are_never_stored(self):
        cid, token, _ = self.reviewed()
        first = self.ok("POST", f"/api/cases/{cid}/otp", token=token, key="k-otp")
        second = self.ok("POST", f"/api/cases/{cid}/otp", token=token, key="k-otp")
        ticket = self.ok("POST", f"/api/cases/{cid}/cafe-ticket", token=token, key="k-cafe")
        again = self.ok("POST", f"/api/cases/{cid}/cafe-ticket", token=token, key="k-cafe")
        self.assertNotEqual(ticket["code"], again["code"])
        operator = self.operator()
        self.ok("POST", f"/api/cafe/tickets/{again['code']}/step", {"step": "ekyc"}, operator, key="k-step")
        stored = repr(self.sql("SELECT * FROM idempotency"))
        for secret in (first["demo_otp"], second["demo_otp"], ticket["code"], again["code"], token, operator,
                       "k-otp", "k-cafe", "k-step"):
            self.assertNotIn(secret, stored)

    def test_create_and_login_responses_are_never_stored(self):
        first = self.ok("POST", "/api/cases", {"lang": "en"}, key="k1")
        second = self.ok("POST", "/api/cases", {"lang": "en"}, key="k1")
        self.assertNotEqual(first["case_id"], second["case_id"])
        self.ok("POST", "/api/cafe/login", {"operator_id": "op1", "pin": PIN}, key="k2")
        self.assertEqual(self.sql("SELECT * FROM idempotency"), [])

    def test_overlong_key(self):
        cid, token = self.new_case()
        self.assertEqual(self.call("POST", f"/api/cases/{cid}/submit", {}, token, "k" * 201)[0], 400)

    def test_replay_never_returns_withdrawn_financial_data(self):
        cid, token = self.profile_case()
        base = f"/api/cases/{cid}"
        self.consent(cid, token, "upi_statement", key="grant")
        self.ok("POST", f"{base}/statement", {"csv": CSV}, token, key="s1")
        self.ok("POST", f"{base}/review", {}, token, key="r1")
        self.consent(cid, token, "upi_statement", False, key="revoke")
        self.assertEqual(self.call("POST", f"{base}/statement", {"csv": CSV}, token, "s1")[0], 403)
        self.assertNotIn("analysis", self.ok("POST", f"{base}/review", {}, token, key="r1"))
        # a late retry of the earlier grant must replay, not grant the withdrawn consent again
        self.consent(cid, token, "upi_statement", key="grant")
        self.assertFalse(self.ok("GET", base, token=token)["consents"]["upi_statement"])

    def test_replay_after_consent_expiry_re_executes(self):
        cid, token = self.profile_case()
        self.consent(cid, token, "upi_statement")
        path = f"/api/cases/{cid}/statement"
        self.ok("POST", path, {"csv": CSV}, token, key="s1")
        self.clock.now += 24 * 3600
        self.assertEqual(self.call("POST", path, {"csv": CSV}, token, "s1")[0], 403)

    def test_data_withdrawn_while_a_request_runs_is_not_stored(self):
        cid, token = self.profile_case()
        self.consent(cid, token, "upi_statement")
        real = self.svc.upload_statement

        def upload_then_revoke(*args):
            result = real(*args)
            self.svc.set_consent(cid, "upi_statement", False)
            return result

        with mock.patch.object(self.svc, "upload_statement", upload_then_revoke):
            self.ok("POST", f"/api/cases/{cid}/statement", {"csv": CSV}, token, key="s1")
        self.assertEqual(self.sql("SELECT * FROM idempotency WHERE scope LIKE '%/statement'"), [])

    def test_case_erased_while_a_request_runs_leaves_nothing(self):
        cid, token = self.new_case()
        real = self.svc.dialog_turn

        def turn_then_erase(*args):
            result = real(*args)
            self.svc.erase_case(cid)
            return result

        with mock.patch.object(self.svc, "dialog_turn", turn_then_erase):
            self.ok("POST", f"/api/cases/{cid}/dialog", {"text": "manufacturing"}, token, key="k1")
        self.assertEqual(self.sql("SELECT * FROM idempotency"), [])

    def test_slow_agent_call_holds_no_store_lock_and_same_key_runs_once(self):
        cid, token = self.new_case()
        self.consent(cid, token, "ai_processing")
        entered, release, calls = threading.Event(), threading.Event(), []

        def slow(field, text, lang, use_llm):
            calls.append(text)
            entered.set()
            release.wait(10)
            return {"value": None, "source": "fallback", "agent": "intake", "reason": "no_value"}

        self.svc.agents.extract = slow
        results = []

        def post():
            results.append(self.ok("POST", f"/api/cases/{cid}/dialog", {"text": "qqq"}, token, key="k1"))

        first, second = threading.Thread(target=post), threading.Thread(target=post)
        first.start()
        self.assertTrue(entered.wait(5))
        second.start()
        self.assertNotEqual(self.new_case()[0], cid)           # the store is free while the agent is busy
        self.ok("GET", f"/api/cases/{cid}", token=token)
        second.join(0.3)
        self.assertTrue(second.is_alive())                     # waits for the first instead of running
        release.set()
        first.join(10); second.join(10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(results[0], results[1])


class Static(Base):
    def test_index_and_files(self):
        status, data, headers = self.call("GET", "/")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        self.assertIn(b"home", data)
        status, data, headers = self.call("GET", "/app.js?v=1")
        self.assertEqual((status, data), (200, b"// js"))
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertEqual(self.call("GET", "/missing.css")[0], 404)

    def test_traversal_does_not_leak(self):
        (self.web / "link.txt").symlink_to(self.tmp / "secret.txt")
        paths = ("/../secret.txt", "/..%2fsecret.txt", "/%2e%2e/secret.txt", "/%2e%2e%2fsecret.txt",
                 "/..%252fsecret.txt", "//..//secret.txt", "/..\\secret.txt", f"/{self.tmp}/secret.txt",
                 "/%2f" + str(self.tmp / "secret.txt").lstrip("/"), "/link.txt", "/%00", "/" + "a" * 5000,
                 "/api/../secret.txt", "/..%2f", "/%2e%2e/")
        for path in paths:
            with self.subTest(path=path[:60]):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                conn.request("GET", path)
                response = conn.getresponse()
                body = response.read()
                conn.close()
                self.assertEqual(response.status, 404)
                self.assertNotIn(b"TOPSECRET", body)

    def test_missing_sample_file_still_answers(self):
        self.server.sample_path = self.tmp / "absent.csv"
        with self.assertLogs("app.server", "ERROR"):
            self.assertEqual(self.call("GET", "/api/sample-statement")[0], 500)

    def test_garbage_request_line_is_answered_quietly(self):
        err = io.StringIO()
        with redirect_stderr(err), socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(b"GET /secret-zz HTTP/x\r\n\r\n")
            reply = b"".join(iter(lambda: sock.recv(4096), b""))
        self.assertNotIn(b"secret-zz", reply)
        self.assertEqual(err.getvalue(), "")

    def test_missing_web_directory(self):
        self.server.web_root = self.tmp / "absent"
        self.assertEqual(self.call("GET", "/")[0], 404)

    def test_security_headers_everywhere(self):
        for method, path in (("GET", "/"), ("GET", "/api/health"), ("GET", "/nope"), ("GET", "/api/nope"),
                             ("GET", "/api/cases/x"), ("PATCH", "/"), ("POST", "/api/cases")):
            with self.subTest(method=method, path=path):
                _, _, headers = self.call(method, path)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                self.assertEqual(headers["Content-Security-Policy"], CSP)
                self.assertNotIn("Python", headers["Server"])
                if path.startswith("/api/"):
                    self.assertEqual(headers["Cache-Control"], "no-store")


class Hardening(Base):
    def raw_request(self, method, path, headers, body=b""):
        """Only the headers given (plus Content-Length): urllib would add its own Host and Content-Type."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for name, value in headers:
            conn.putheader(name, value)
        if body:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body or None)
        response = conn.getresponse()
        return response.status, response.read()

    def guess(self, address, pin="000000"):
        try:
            self.server.check_pin(address, pin)
        except HttpError as e:
            return e.status
        return 200

    def test_ipv6_clients_are_counted_per_64(self):
        self.assertEqual([self.guess(f"2001:db8:1:2::{n}") for n in range(1, 6)], [401] * 5)
        self.assertEqual(self.guess("2001:db8:1:2:aaaa:bbbb:cccc:9", PIN), 429)
        self.assertEqual(self.guess("2001:db8:1:3::1", PIN), 200)
        self.assertEqual([self.guess("fe80::1%eth0") for _ in range(5)], [401] * 5)
        self.assertEqual(self.guess("fe80::2%eth1"), 429)

    def test_ipv4_mapped_clients_stay_separate(self):
        self.assertEqual([self.guess("::ffff:10.0.0.1") for _ in range(5)], [401] * 5)
        self.assertEqual(self.guess("10.0.0.1", PIN), 429)
        self.assertEqual(self.guess("::ffff:10.0.0.2", PIN), 200)

    def test_global_pin_cap_still_lets_a_clean_client_in(self):
        self.assertEqual([self.guess(f"10.0.{n}.1") for n in range(20)], [401] * 20)
        self.assertEqual(self.guess("10.0.0.1"), 429)         # one failure is enough once the cap is reached
        self.assertEqual(self.guess("10.0.0.1", PIN), 429)
        self.assertEqual(self.guess("192.0.2.7", PIN), 200)   # the real operator
        self.assertEqual(self.guess("192.0.2.8"), 401)        # a clean client gets one guess...
        self.assertEqual(self.guess("192.0.2.8", PIN), 429)   # ...and no second
        self.clock.now += 301
        self.assertEqual(self.guess("10.0.0.1", PIN), 200)
        self.assertEqual(self.server._pin_failures, {})

    def test_per_client_limit_holds_below_the_global_cap(self):
        self.assertEqual([self.guess("10.0.0.1") for _ in range(6)], [401] * 5 + [429])
        self.assertEqual(self.guess("10.0.0.2"), 401)

    def test_pin_table_stays_bounded_with_many_addresses(self):
        statuses = [self.guess(f"10.{n // 250}.{n % 250}.1") for n in range(2000)]
        self.assertEqual(statuses, [401] * 256 + [429] * 1744)
        self.assertEqual(len(self.server._pin_failures), 256)
        self.assertLessEqual(max(map(len, self.server._pin_failures.values())), 5)
        self.assertEqual(self.guess("192.0.2.7", PIN), 429)   # full: no new client is checked, so guesses stay capped
        self.clock.now += 301
        self.assertEqual(self.guess("192.0.2.7", PIN), 200)

    def test_short_pin_is_refused(self):
        for pin in ("", "1", "123456", "1234567"):
            with self.subTest(pin), self.assertRaises(ValueError):
                make_server(self.svc, "127.0.0.1", 0, pin)
        make_server(self.svc, "127.0.0.1", 0, "12345678").server_close()
        env = {"CAFE_OPERATOR_PIN": "3133731", "PORT": "0", "DB_PATH": str(self.tmp / "m.db")}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(entry, "load_env"), redirect_stdout(out), \
                mock.patch.object(entry.logging, "basicConfig"), self.assertRaises(SystemExit) as stopped, \
                mock.patch("app.server.Server.serve_forever", side_effect=AssertionError("started")):
            entry.main()
        self.assertIn("at least 8", str(stopped.exception))
        self.assertNotIn("3133731", str(stopped.exception) + out.getvalue())

    def test_cross_origin_style_posts_are_refused_and_not_counted(self):
        body = json.dumps({"operator_id": "op1", "pin": "000000"}).encode()
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
            for _ in range(10):
                status, data, _ = self.call("POST", "/api/cafe/login", raw=body, content_type=kind)
                self.assertEqual((status, data["error"]), (415, "unsupported_media_type"), kind)
        host = ("Host", f"127.0.0.1:{self.port}")
        self.assertEqual(self.raw_request("POST", "/api/cafe/login", [host], body)[0], 415)
        self.assertEqual(self.server._pin_failures, {})
        self.assertTrue(self.operator())
        self.assertEqual(self.call("POST", "/api/cases", raw=b'{"lang":"en"}',
                                   content_type="Application/JSON; charset=utf-8")[0], 200)
        self.assertEqual(self.raw_request("POST", "/api/cases/x/submit", [host])[0], 401)    # no body: no type needed

    def test_host_allow_list_on_loopback(self):
        port = self.port
        for host in (f"localhost:{port}", f"LocalHost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"):
            with self.subTest(host):
                self.assertEqual(self.raw_request("GET", "/api/health", [("Host", host)])[0], 200)
        bad = ([], [("Host", "evil.example")], [("Host", f"evil.example:{port}")], [("Host", "127.0.0.1")],
               [("Host", f"127.0.0.1:{port + 1}")], [("Host", f"127.0.0.1.evil.example:{port}")],
               [("Host", f"127.0.0.1:{port}"), ("Host", "evil.example")])
        for headers in bad:
            for path in ("/api/health", "/"):
                with self.subTest(headers=headers, path=path):
                    status, data = self.raw_request("GET", path, headers)
                    self.assertEqual((status, json.loads(data)["error"]), (421, "misdirected"))
        body = json.dumps({"operator_id": "op1", "pin": "000000"}).encode()
        headers = [("Host", "evil.example"), ("Content-Type", "application/json")]
        self.assertEqual(self.raw_request("POST", "/api/cafe/login", headers, body)[0], 421)
        self.assertEqual(self.server._pin_failures, {})

    def test_host_list_applies_only_to_loopback_binds(self):
        self.assertIsNone(allowed_hosts("0.0.0.0", 8000))
        self.assertIsNone(allowed_hosts("192.168.1.4", 8000))
        self.assertIn("127.0.0.2:8000", allowed_hosts("127.0.0.2", 8000))
        self.assertIn("[::1]:8000", allowed_hosts("::1", 8000))
        self.assertIn("localhost", allowed_hosts("127.0.0.1", 80))         # browsers leave out port 80

    def look_up(self, address, operator_id, code="WRONG"):
        try:
            self.server.check_code(address, operator_id, code)
        except HttpError as e:
            return e.status
        return 200

    def test_unknown_cafe_codes_are_limited_and_a_new_login_does_not_reset_it(self):
        cid, token = self.profile_case()
        self.consent(cid, token, "cafe_assist")
        code = self.ok("POST", f"/api/cases/{cid}/cafe-ticket", token=token)["code"]
        operator = self.operator()
        for _ in range(12):                                   # real codes never count
            self.ok("GET", f"/api/cafe/tickets/{code}", token=operator)
        statuses = [self.call("GET", f"/api/cafe/tickets/WRONG{n}", token=operator)[0] for n in range(5)]
        statuses += [self.call("POST", f"/api/cafe/tickets/WRONG{n}/step", {"step": "ekyc"}, operator)[0]
                     for n in range(5)]
        self.assertEqual(statuses, [404] * 10)
        for who in (operator, self.operator(), self.operator("op2")):          # same token, same id, same address
            for method, path, body in (("GET", "WRONG", None), ("GET", code, None),
                                       ("POST", f"{code}/step", {"step": "ekyc"})):
                status, data, _ = self.call(method, f"/api/cafe/tickets/{path}", body, who)
                self.assertEqual((status, data["error"]), (429, "too_many_requests"), path)
        self.clock.now += 301
        self.ok("GET", f"/api/cafe/tickets/{code}", token=self.operator())
        self.assertEqual(self.server._code_misses, [])

    def test_code_misses_count_per_client_address(self):
        self.assertEqual([self.look_up(f"2001:db8:1:2::{n}", f"op{n}") for n in range(1, 11)], [200] * 10)
        self.assertEqual(self.look_up("2001:db8:1:2:ffff::1", "fresh"), 429)
        self.assertEqual(self.look_up("2001:db8:1:3::1", "fresh"), 200)

    def test_code_misses_count_per_operator_id(self):
        self.assertEqual([self.look_up(f"10.0.0.{n}", "op1") for n in range(10)], [200] * 10)
        self.assertEqual(self.look_up("10.0.1.1", "op1"), 429)
        self.assertEqual(self.look_up("10.0.1.1", "op2"), 200)

    def test_code_misses_have_a_global_cap_and_bounded_memory(self):
        self.assertEqual([self.look_up(f"10.0.0.{n}", f"op{n}") for n in range(30)], [200] * 30)
        self.assertEqual({self.look_up(f"10.1.{n}.1", f"other{n}") for n in range(200)}, {429})
        self.assertEqual(len(self.server._code_misses), 30)
        self.clock.now += 301
        self.assertEqual(self.look_up("10.1.0.1", "other"), 200)

    def test_parallel_code_guesses_do_not_beat_the_limit(self):
        operator, statuses = self.operator(), []
        threads = [threading.Thread(target=lambda: statuses.append(
            self.call("GET", "/api/cafe/tickets/WRONG", token=operator)[0])) for _ in range(20)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sorted(statuses), [404] * 10 + [429] * 10)

    def test_errors_before_routing_are_not_logged_as_static(self):
        with self.assertLogs("app.server", "INFO") as logs:
            self.call("POST", "/api/cases", raw=b" " * ((1 << 20) + 1))
            self.raw_request("GET", "/api/health", [("Host", "evil.example")])
            self.call("POST", "/api/cafe/login", raw=b"{}", content_type="text/plain")
        lines = [line.split(":", 2)[2] for line in logs.output]
        self.assertEqual(lines, ["POST /api/? 413", "GET /api/? 421", "POST /api/? 415"])


class Language(Base):
    def test_change_mid_conversation_keeps_answers(self):
        cid, token = self.new_case("kn")
        base = f"/api/cases/{cid}"
        self.ok("POST", f"{base}/dialog", {"text": "service"}, token)
        self.ok("POST", f"{base}/dialog", {"text": "yes"}, token)
        info = self.ok("POST", f"{base}/language", {"lang": "hi"}, token)
        self.assertEqual((info["lang"], info["answers"]), ("hi", {"sector": "service"}))
        self.assertEqual(info["prompt"]["text"], "आपको कितना पैसा चाहिए?")
        self.assertEqual(self.call("POST", f"{base}/language", {"lang": "xx"}, token)[0], 400)
        self.assertEqual(self.call("POST", f"{base}/language", {"lang": "en"})[0], 401)


class BehindProxy(Base):
    def guess(self, pin, visitor):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/cafe/login", method="POST",
            data=json.dumps({"operator_id": "op1", "pin": pin}).encode(),
            headers={"Content-Type": "application/json", "X-Forwarded-For": f"{visitor}, 10.0.0.1"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as error:
            with error:
                return error.code

    def test_one_visitor_does_not_lock_out_another(self):
        self.server.trust_proxy = True
        self.assertEqual([self.guess("00000000", "203.0.113.5") for _ in range(5)], [401] * 5)
        self.assertEqual(self.guess(PIN, "203.0.113.5"), 429)
        self.assertEqual(self.guess(PIN, "203.0.113.6"), 200)

    def test_forwarded_header_is_ignored_without_a_proxy(self):
        self.assertEqual([self.guess("00000000", f"203.0.113.{n}") for n in range(5)], [401] * 5)
        self.assertEqual(self.guess(PIN, "203.0.113.99"), 429)


class Entry(unittest.TestCase):
    def test_env_file_is_simple_and_existing_env_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("# comment\n\nPORT=9001\nHOST = 0.0.0.0\nLYZR_API_KEY=\"a=b\"\nbroken line\n")
            env = {"PORT": "7000"}
            entry.load_env(path, env)
            self.assertEqual(env, {"PORT": "7000", "HOST": "0.0.0.0", "LYZR_API_KEY": "a=b"})
            entry.load_env(Path(tmp) / "absent", env)

    def test_documented_env_blocks_can_be_pasted_as_they_are(self):
        # load_env keeps everything after "=", so a comment on the same line would become part of the value
        for name in ("README.md", "docs/lyzr_agents.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            blocks = [b for b in text.split("```")[1::2] if "LYZR_API_KEY=" in b]
            self.assertEqual(len(blocks), 1, name)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / ".env"
                path.write_text(blocks[0], encoding="utf-8")
                env = {}
                entry.load_env(path, env)
            self.assertEqual([k for k, v in env.items() if "#" in v], [], name)
            self.assertEqual([k for k, v in env.items() if k.startswith("LYZR_") and v], [], name)
            chosen = entry.settings(env)
            self.assertEqual({k: chosen[k] for k in ("host", "port", "db_path", "demo_mode", "pin_generated")},
                             {"host": "127.0.0.1", "port": 8000, "db_path": "udyami.db", "demo_mode": True,
                              "pin_generated": True}, name)
            self.assertRegex(chosen["pin"], r"^\d{8}$")
            self.assertFalse(AgentHub.from_env(env).configured, name)

    def test_settings(self):
        defaults = entry.settings({})
        self.assertEqual({k: defaults[k] for k in ("host", "port", "db_path", "demo_mode", "pin_generated")},
                         {"host": "127.0.0.1", "port": 8000, "db_path": "udyami.db", "demo_mode": True,
                          "pin_generated": True})
        self.assertRegex(defaults["pin"], r"^\d{8}$")
        chosen = entry.settings({"HOST": "0.0.0.0", "PORT": "9", "DB_PATH": "x.db", "DEMO_MODE": "0",
                                 "CAFE_OPERATOR_PIN": "11122233"})
        self.assertEqual(chosen, {"host": "0.0.0.0", "port": 9, "db_path": "x.db", "demo_mode": False,
                                  "pin": "11122233", "pin_generated": False, "trust_proxy": False})
        self.assertTrue(entry.settings({"RENDER": "true"})["trust_proxy"])
        self.assertFalse(entry.settings({"DEMO_MODE": "false"})["demo_mode"])
        with mock.patch.object(entry.secrets, "randbelow", return_value=42) as drawn:
            self.assertEqual(entry.settings({})["pin"], "00000042")
        drawn.assert_called_once_with(10 ** 8)


if __name__ == "__main__":
    unittest.main()
