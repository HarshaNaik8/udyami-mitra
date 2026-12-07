"""Stdlib HTTP API over CaseService, plus static files from `web/`.

Every case route needs that case's owner token: a case id alone authorises nothing. Café routes need an operator token.
Bodies, tokens, OTPs and café codes are never logged. No store transaction here spans a network call.
Wrong PINs and unknown café codes are rate limited; POST bodies must be JSON; a loopback server checks the Host header.
"""
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import re
import secrets
import socket
import sys
import threading
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from .service import ServiceError

log = logging.getLogger("app.server")

ROOT = Path(__file__).resolve().parent.parent
MAX_BODY = 1 << 20
DRAIN_LIMIT = 8 * MAX_BODY                # read this much of an oversized body so the client can see the 413
MAX_KEY = 200
OPERATOR_TTL_S = 8 * 3600
# Two trade-offs are accepted, so that an operator with no wrong PIN can still log in during a flood:
#  - once PIN_CLIENTS (256) failing clients are tracked, addresses not among them are refused until entries lapse;
#  - once CODE_MISSES_TOTAL unknown café codes are counted, all café lookups are refused for up to 5 minutes.
# The PIN guessing rate this leaves (about 270 per 5 minutes) is why a PIN needs at least 8 characters.
MIN_PIN = 8
PIN_WINDOW_S = 300
PIN_FAILURES = 5                          # wrong PINs per client
PIN_FAILURES_TOTAL = 20                   # from all clients: after this, only a client with none gets a guess
PIN_CLIENTS = 256                         # failing clients remembered; when full, no new client is checked
CODE_WINDOW_S = 300
CODE_MISSES, CODE_MISSES_TOTAL = 10, 30   # unknown café codes: per client and per operator_id; from everyone
STATUS = {"not_found": 404, "forbidden": 403, "bad_request": 400, "conflict": 409, "consent_required": 403}
SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                                "object-src 'none'; frame-ancestors 'none'"),
)
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml", ".png": "image/png",
         ".ico": "image/x-icon", ".mp3": "audio/mpeg", ".txt": "text/plain; charset=utf-8"}


class HttpError(Exception):
    def __init__(self, status, code, message, headers=()):
        super().__init__(message)
        self.status, self.code, self.headers = status, code, headers


def _unauthorized(message="a valid token is required"):
    return HttpError(401, "unauthorized", message, (("WWW-Authenticate", "Bearer"),))


def _too_many(message):
    return HttpError(429, "too_many_requests", message)


def _client_key(address) -> str:
    """Who a PIN guess is counted against. One IPv6 user usually holds a whole /64."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return address
    if ip.version == 4:
        return str(ip)
    return str(ip.ipv4_mapped or ipaddress.ip_network((int(ip) >> 64 << 64, 64)))


def allowed_hosts(bound, port):
    """Host header values a loopback server answers to (against DNS rebinding), or None for any other bind."""
    ip = ipaddress.ip_address(bound)
    if not ip.is_loopback:
        return None
    names = {"localhost", "127.0.0.1", "[::1]", f"[{ip}]" if ip.version == 6 else str(ip)}
    return {f"{n}:{port}" for n in names} | (names if port == 80 else set())


def _sha(data) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8", "surrogatepass")).hexdigest()


def _json_body(raw) -> dict:
    def reject(_):
        raise ValueError

    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=reject) if raw.strip() else {}
        json.dumps(body, ensure_ascii=False).encode("utf-8")      # lone surrogates cannot be stored or sent back
    except (ValueError, RecursionError):
        raise HttpError(400, "bad_request", "the body is not valid JSON") from None
    if not isinstance(body, dict):
        raise HttpError(400, "bad_request", "the body must be a JSON object")
    return body


def _qr_svg(text):
    """A standalone SVG QR code, or None when the optional `segno` package is not installed."""
    try:
        import segno
    except ImportError:
        return None
    buffer = io.BytesIO()
    segno.make(text).save(buffer, kind="svg", scale=4)
    return buffer.getvalue().decode("utf-8")


# ---- case actions: (service, case_id, body) -> response

CASE_ACTIONS = {
    ("GET", ""): lambda s, cid, b: s.get_case(cid),
    ("DELETE", ""): lambda s, cid, b: s.erase_case(cid),
    ("POST", "language"): lambda s, cid, b: s.set_language(cid, b.get("lang")),
    ("POST", "dialog"): lambda s, cid, b: s.dialog_turn(cid, b.get("text")),
    ("POST", "answer"): lambda s, cid, b: s.set_answer(cid, b.get("field"), b.get("value")),
    ("POST", "consent"): lambda s, cid, b: s.set_consent(cid, b.get("scope"), b.get("granted")),
    ("POST", "statement"): lambda s, cid, b: s.upload_statement(cid, b.get("csv"), b.get("margin_pct", 25)),
    ("GET", "review"): lambda s, cid, b: s.build_review(cid),
    ("POST", "review"): lambda s, cid, b: s.build_review(cid),
    ("POST", "otp"): lambda s, cid, b: s.request_otp(cid),
    ("POST", "approve"): lambda s, cid, b: s.approve(cid, b.get("otp"), b.get("packet_hash")),
    ("POST", "submit"): lambda s, cid, b: s.submit(cid),
    ("POST", "cafe-ticket"): lambda s, cid, b: _cafe_ticket(s, cid),
    ("GET", "audit"): lambda s, cid, b: s.audit_trail(cid),
}
# These replies carry a one-time code in the clear, so they are never kept for replay.
NEVER_STORED = ("otp", "cafe-ticket")


def _cafe_ticket(service, case_id):
    ticket = service.cafe_ticket(case_id)
    return {**ticket, "qr_svg": _qr_svg(ticket["qr_text"])}


class Server(ThreadingHTTPServer):
    request_queue_size = 64

    def __init__(self, address, service, operator_pin, web_root, sample_path, trust_proxy=False):
        if len(operator_pin) < MIN_PIN:
            raise ValueError(f"the Cafe operator PIN must be at least {MIN_PIN} characters")
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, Handler)
        self.service, self.operator_pin = service, operator_pin
        self.trust_proxy = trust_proxy
        self.web_root, self.sample_path = Path(web_root), Path(sample_path)
        self.allowed_hosts = allowed_hosts(*self.server_address[:2])
        self._pin_lock, self._pin_failures = threading.Lock(), {}     # client -> times of its wrong PINs
        self._code_lock, self._code_misses = threading.Lock(), []     # (time, client, operator_id)
        self._key_lock, self._keys = threading.Lock(), {}

    def handle_error(self, request, client_address):
        error = sys.exc_info()[0]
        if not issubclass(error, OSError):                    # a client that hung up is not worth a line
            log.error("request failed: %s", error.__name__)

    def check_pin(self, address, pin):
        """One guess. Checked and counted under one lock, so parallel guesses cannot slip past the limits.

        Under a flood from many addresses, an operator with no wrong PIN of their own can still log in.
        """
        client = _client_key(address)
        with self._pin_lock:
            now = self.service.clock()
            self._pin_failures = {c: kept for c, times in self._pin_failures.items()
                                  if (kept := [t for t in times if now - t < PIN_WINDOW_S])}
            own = len(self._pin_failures.get(client, ()))
            crowded = sum(map(len, self._pin_failures.values())) >= PIN_FAILURES_TOTAL
            if (own >= PIN_FAILURES or (own and crowded)
                    or (not own and len(self._pin_failures) >= PIN_CLIENTS)):
                raise _too_many("too many wrong PINs: try again later")
            if not hmac.compare_digest(pin.encode("utf-8"), self.operator_pin.encode("utf-8")):
                self._pin_failures.setdefault(client, []).append(now)
                raise _unauthorized("wrong PIN")

    def check_code(self, address, operator_id, code):
        """Before a café lookup: refuse whoever keeps naming codes that do not exist, and count this one.

        Counted by address and operator_id, not by token, so logging in again does not start afresh.
        """
        client = _client_key(address)
        with self._code_lock:
            now = self.service.clock()
            self._code_misses = [m for m in self._code_misses if now - m[0] < CODE_WINDOW_S]
            if (len(self._code_misses) >= CODE_MISSES_TOTAL
                    or sum(c == client for _, c, _ in self._code_misses) >= CODE_MISSES
                    or sum(o == operator_id for _, _, o in self._code_misses) >= CODE_MISSES):
                raise _too_many("too many unknown Cafe codes: try again later")
            if not self.service.cafe_code_known(code):
                self._code_misses.append((now, client, operator_id))

    @contextmanager
    def key_lock(self, name):
        """Serialise requests that share an idempotency key; the store lock is not held meanwhile."""
        with self._key_lock:
            entry = self._keys.setdefault(name, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._key_lock:
                entry[1] -= 1
                if not entry[1]:
                    del self._keys[name]


def make_server(service, host, port, operator_pin, web_root=ROOT / "web",
                sample_path=ROOT / "eval" / "sample_statement.csv", trust_proxy=False) -> Server:
    return Server((host, port), service, operator_pin, web_root, sample_path, trust_proxy)


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "udyami", ""
    timeout = 30                                              # a stalled client does not keep its thread

    def version_string(self):
        return self.server_version

    def log_message(self, format, *args):
        pass          # the default writes the raw request line, which can hold a café code; see _dispatch

    def end_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        """The base class's own refusals (bad request line, unknown method): same shape, nothing echoed."""
        self.close_connection = True
        self._send_json(int(code), {"error": "bad_request", "message": "the request was not accepted"})

    def _send(self, status, content_type, data, cache, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(data)

    def _send_json(self, status, body, headers=()):
        self._send(status, TYPES[".json"], json.dumps(body, ensure_ascii=False).encode("utf-8"), "no-store", headers)

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def _dispatch(self):
        path = self.path.split("?", 1)[0]
        api = path == "/api" or path.startswith("/api/")
        self.route = "/api/?" if api else "static"            # a template, never the raw path: that is what is logged
        headers = ()
        try:
            raw = self._read_body()
            self._check_headers(api, raw)
            if api:
                status, body = 200, self._api(path, raw)
            elif self.command != "GET":
                raise HttpError(405, "method_not_allowed", "method not allowed")
            else:
                self._static(path)
                log.info("%s %s 200", self.command, self.route)
                return
        except HttpError as e:
            status, body, headers = e.status, {"error": e.code, "message": str(e)}, e.headers
        except ServiceError as e:
            status, body = STATUS.get(e.code, 400), {"error": e.code, "message": str(e)}
        except (ConnectionError, TimeoutError):
            raise                                             # the connection itself failed
        except Exception as e:
            where = traceback.extract_tb(e.__traceback__)[-1]
            # type and place only: the message may quote what the client sent
            log.error("unhandled %s at %s:%s on %s", type(e).__name__, Path(where.filename).name, where.lineno,
                      self.route)
            status, body = 500, {"error": "internal", "message": "something went wrong"}
        log.info("%s %s %s", self.command, self.route, status)
        self._send_json(status, body, headers)

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(400, "bad_request", "send the body with a Content-Length")
        declared = (self.headers.get("Content-Length") or "0").strip()
        if not re.fullmatch(r"\d{1,12}", declared, re.ASCII):
            raise HttpError(400, "bad_request", "bad Content-Length")
        length = int(declared)
        if length > MAX_BODY:
            left = min(length, DRAIN_LIMIT)
            while left and (chunk := self.rfile.read(min(left, 65536))):
                left -= len(chunk)
            raise HttpError(413, "too_large", "the body is larger than 1 MiB")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise HttpError(400, "bad_request", "the body is shorter than its Content-Length")
        return raw

    def _check_headers(self, api, raw):
        allowed = self.server.allowed_hosts
        if allowed is not None:
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or hosts[0].strip().lower() not in allowed:
                raise HttpError(421, "misdirected", "this server does not answer to that host name")
        # another site's page can post text or form data without asking the browser first, but not JSON
        if api and raw and self.command == "POST" and self.headers.get_content_type() != "application/json":
            raise HttpError(415, "unsupported_media_type", "send the body as application/json")

    # ---- API

    def _api(self, path, raw):
        parts = path.split("/")[2:]
        match parts:
            case ["health"]:
                self._expect("/api/health", "GET")
                service = self.server.service
                return {"ok": True, "demo_mode": service.demo_mode, "lyzr_configured": service.agents.configured}
            case ["sample-statement"]:
                self._expect("/api/sample-statement", "GET")
                return {"csv": self.server.sample_path.read_text(encoding="utf-8")}
            case ["cases"]:
                self._expect("/api/cases", "POST")
                return self._create_case(_json_body(raw))
            case ["cases", case_id, *rest] if case_id and len(rest) <= 1 and rest != [""]:
                return self._case(path, case_id, rest[0] if rest else "", raw)
            case ["cafe", "login"]:
                self._expect("/api/cafe/login", "POST")
                return self._login(_json_body(raw))
            case ["cafe", "tickets", code] if code:
                self._expect("/api/cafe/tickets/{code}", "GET")
                operator = self._token("operator")
                self.server.check_code(self._visitor(), operator["operator_id"], code)
                return self.server.service.cafe_open(code, operator["operator_id"])
            case ["cafe", "tickets", code, "step"] if code:
                self._expect("/api/cafe/tickets/{code}/step", "POST")
                operator, step = self._token("operator"), _json_body(raw).get("step")
                self.server.check_code(self._visitor(), operator["operator_id"], code)
                # not stored for replay: a repeated step changes nothing, and the access checks must run every time
                return self.server.service.cafe_step(code, operator["operator_id"], step)
        raise HttpError(404, "not_found", "no such route")

    def _visitor(self):
        """The address the rate limits count against.

        Behind a proxy the socket address is the proxy's, so every visitor would share one lockout. The forwarded
        address can be forged by someone calling the backend directly; that is no worse than guessing from many
        addresses, which the limits across all clients already bound.
        """
        if self.server.trust_proxy:
            forwarded = (self.headers.get("X-Nf-Client-Connection-Ip")
                         or (self.headers.get("X-Forwarded-For") or "").split(",")[0]).strip()
            try:
                return str(ipaddress.ip_address(forwarded))
            except ValueError:
                pass
        return self.client_address[0]

    def _expect(self, route, *methods):
        self.route = route
        if self.command not in methods:
            raise HttpError(405, "method_not_allowed", "method not allowed", (("Allow", ", ".join(methods)),))

    def _token(self, role, case_id=""):
        """The stored row for the bearer token: 401 if there is none, 403 if it is for something else."""
        scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
        service = self.server.service
        row = service.store.get_token(_sha(token.strip())) if scheme.lower() == "bearer" and token.strip() else None
        if row is None or (row["expires"] is not None and service.clock() >= row["expires"]):
            raise _unauthorized()
        if row["role"] != role or row["case_id"] != case_id:
            raise HttpError(403, "forbidden", "this token does not allow that")
        return row

    def _create_case(self, body):
        service, token = self.server.service, secrets.token_urlsafe(32)
        with service.store.transaction():                     # a case never exists without its owner's token
            made = service.create_case(body.get("lang"))
            service.store.put_token(_sha(token), "owner", case_id=made["case_id"])
        return {**made, "owner_token": token}

    def _login(self, body):
        operator_id, pin = body.get("operator_id"), body.get("pin")
        if not isinstance(operator_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", operator_id):
            raise HttpError(400, "bad_request", "operator_id must be 1-40 letters, digits, dots, dashes or underscores")
        if not isinstance(pin, str):
            raise HttpError(400, "bad_request", "pin must be a string")
        self.server.check_pin(self._visitor(), pin)
        service, token = self.server.service, secrets.token_urlsafe(32)
        now = service.clock()
        service.store.delete_expired_tokens(now)
        service.store.put_token(_sha(token), "operator", operator_id=operator_id, expires=now + OPERATOR_TTL_S)
        return {"operator_token": token, "expires_in": OPERATOR_TTL_S}

    def _case(self, path, case_id, action, raw):
        methods = [m for m, a in CASE_ACTIONS if a == action]
        if not methods:
            raise HttpError(404, "not_found", "no such route")
        self._expect("/api/cases/{id}" + (f"/{action}" if action else ""), *methods)
        token_hash = self._token("owner", case_id)["token_hash"]
        service, run = self.server.service, CASE_ACTIONS[self.command, action]
        body = _json_body(raw) if self.command == "POST" else {}
        key = self.headers.get("Idempotency-Key")
        if self.command != "POST" or key is None or action in NEVER_STORED:
            return run(service, case_id, body)
        if not 0 < len(key) <= MAX_KEY:
            raise HttpError(400, "bad_request", f"Idempotency-Key must be 1-{MAX_KEY} characters")
        scope, body_hash = f"{token_hash}:{path}", _sha(raw)
        with self.server.key_lock((scope, key)):
            service.get_case(case_id)             # first drop stored replies that a lapsed consent no longer covers
            stored = service.store.idem_get(scope, key)
            if stored is not None:
                if stored["body_hash"] != body_hash:
                    raise HttpError(409, "conflict", "this Idempotency-Key was used with a different body")
                return stored["response"]
            result = run(service, case_id, body)              # outside any transaction: may call the network
            self._remember(scope, key, case_id, body_hash, action, result)
            return result

    def _remember(self, scope, key, case_id, body_hash, action, result):
        """Keep a successful reply, unless what it repeats was erased or withdrawn while it was being made."""
        service = self.server.service
        with service.store.transaction():
            if service.store.get_case(case_id) is None:
                return
            service.get_case(case_id)                         # applies any consent that has lapsed
            case = service.store.get_case(case_id)
            if action == "statement" and result != case["analysis"]:
                return
            if action == "review" and "packet" in result:
                if {k: v for k, v in result.items() if k not in ("narration", "agent_trace")} != case["review"]:
                    return
            service.store.idem_put(scope, key, case_id, body_hash, 200, result, service.clock())

    # ---- static files

    def _static(self, path):
        """A file inside the web root, after decoding once and resolving links; anything else is 404."""
        missing = HttpError(404, "not_found", "no such file")
        relative = unquote(path)[1:] or "index.html"
        try:
            root = self.server.web_root.resolve()
            target = (root / relative).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                raise missing
            data = target.read_bytes()
        except (OSError, ValueError, RuntimeError):           # name too long, NUL byte, link loop
            raise missing from None
        self._send(200, TYPES.get(target.suffix.lower(), "application/octet-stream"), data, "no-cache")
