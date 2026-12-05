# Udyami Mitra Prototype: Implementation Plan

Spec: `docs/spec.md`

## Global Constraints
- Python 3.12+ standard library only (optional `segno` for QR SVG; code must work without it). No frameworks, no JS build step, no CDN or remote fonts.
- Tests: `unittest`, run with `python3 -m unittest discover -s tests` from the repo root; output must be clean (no warnings, no stray prints). The 25 existing tests stay green.
- Deterministic core in `msme_credit/` produces every number, eligibility verdict and score. An LLM never computes or overrides them.
- Languages: `en`, `hi`, `kn`, `ta`, `te`.
- Simulated integrations are labelled `SIMULATED` in API responses and UI.
- Never persist raw statements, Aadhaar or account numbers. Never log or return secrets.
- Approval is by the owner only, bound to the exact packet hash. Café operators and agents can never approve.
- Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Never push.

## Existing core (read these files before using them)
`msme_credit/rules.py` (RULES, cite), `matcher.py` (Profile dataclass, match, assert_all_cited; Claim(text, cites)), `cashflow.py` (parse_statement(csv_text, consents), analyse(rows, margin_pct, existing_obligation_monthly), dscr(analysis, loan_amount, annual_rate_pct, tenure_months)), `risk.py` (score(dscr, inflow_cv, months), synthetic_population, evaluate, brier, calibration_bins, fairness_audit), `consent.py` (SCOPES, ConsentError, packet_hash, AuditLog, ConsentRegistry, ApprovalGate), `cam.py` (build_cam, cafe_packet, DOC_CHECKLIST), `intake.py` (parse_amount, parse_yes_no, parse_greenfield, QUESTIONS), `orchestrator.py`.

---

## Task 1: Multilingual dialog engine

**Files:** create `app/__init__.py`, `app/dialog.py`, `tests/test_dialog.py`.

**Purpose:** a pure, JSON-serialisable state machine that collects the matcher profile one question at a time, reads each answer back, and stores it only after the owner confirms.

**Interface (exact):**
```python
LANGS = ("en", "hi", "kn", "ta", "te")
def new_state(lang: str) -> dict            # {"lang", "answers": {}, "pending": None, "done": False}
def current_field(state) -> str | None
def prompt(state) -> dict                   # {"field", "kind", "text", "options": [{"value","label"}], "done"}
def turn(state, text: str) -> tuple[dict, dict]   # (new_state, reply); never mutates input
def set_answer(state, field: str, value) -> dict  # validated direct set (tap input / LLM extraction) -> becomes pending, still needs confirm
def profile_kwargs(state) -> dict           # kwargs for msme_credit.matcher.Profile; raises ValueError if not done
```
`reply` = `{"type": "readback"|"question"|"retry"|"done", "text": str, "field": str|None, "options": [...]}`.

**Fields, in order, with `kind` and stored value:**
1. `sector` (choice): manufacturing | service | trading | agri_allied
2. `loan_needed` (amount): int rupees, valid 1_000..100_000_000
3. `greenfield` (choice): True (new business) | False (already running)
4. `location` (choice): rural | urban
5. `age` (number): int 18..100; under 18 or over 100 → retry
6. `gender` (choice, skippable): FEMALE | MALE | OTHER | UNDISCLOSED
7. `category` (choice, skippable): SC | ST | OBC | MINORITY | GENERAL
8. `prior_tarun_repaid` (yesno): only asked when loan_needed > 1_000_000, otherwise auto False
9. `in_default` (yesno)

**Behaviour:**
- Flow per field: question → parsed value becomes `pending` and a `readback` reply ("<value in words/₹ grouping>. Is this correct?") → yes commits and asks the next; no discards and repeats the question; unparseable → `retry` with the options listed.
- While pending, a new parseable value for the same field replaces the pending one (owner corrects themselves).
- `skip` words ("skip", "छोड़ें", "ಬಿಡಿ", "தவிர்", "వదిలేయి") on skippable fields store UNDISCLOSED / GENERAL after confirmation. The gender and category questions must say the answer is used only to check scheme eligibility and can be skipped.
- Parsers accept English plus the native-script and common romanised words in all five languages, Indic digits, and option labels exactly as displayed. Reuse `msme_credit.intake` (`parse_amount`, `parse_yes_no`); extend `intake.py` only if needed (keep existing tests green). "no" must never be matched inside another word.
- Amount read-back uses Indian grouping (₹5,00,000).
- Every prompt, option label, read-back and retry text exists in all five languages.

**Tests:** full happy path in `en` and in `kn`; Hindi amount "पाँच लाख" is NOT required (digits + unit words are: "5 लाख"); correction while pending; reject path; under-age retry; Tarun question appears only above ₹10 lakh; skip; `profile_kwargs` builds a valid `Profile`; every field has all 5 languages; state round-trips through `json.dumps`.

---

## Task 2: SQLite persistence and case service

**Files:** create `app/store.py`, `app/service.py`, `tests/test_service.py`; modify `msme_credit/consent.py` (add scope `"ai_processing"`).

**Store:** `Store(path: str)` over `sqlite3` (thread-safe: one lock, `check_same_thread=False`, parameterised SQL only). Persists cases (dialog state, derived cashflow analysis, status), consents, a hash-chained audit log per case, OTPs (hashed), approvals, café tickets, idempotency keys. Provide store-backed consent and audit objects compatible with `msme_credit` usage: `consents.require(scope)` raises `ConsentError`; `audit.add(actor, action, detail)`; `audit.verify() -> bool` detects any edited row.

**Service interface (exact):**
```python
class ServiceError(Exception):  # .code in {"not_found","forbidden","bad_request","conflict","consent_required"}
class CaseService:
    def __init__(self, store, clock=time.time, demo_mode=True)
    def create_case(self, lang) -> dict          # {"case_id","prompt"}
    def dialog_turn(self, case_id, text) -> dict  # dialog reply
    def set_answer(self, case_id, field, value) -> dict
    def get_case(self, case_id) -> dict           # status, answers, consents, prompt, has_statement
    def set_consent(self, case_id, scope, granted: bool) -> dict
    def upload_statement(self, case_id, csv_text, margin_pct=25) -> dict  # analysis
    def build_review(self, case_id) -> dict
    def request_otp(self, case_id) -> dict
    def approve(self, case_id, otp, packet_hash) -> dict
    def submit(self, case_id) -> dict
    def cafe_ticket(self, case_id) -> dict        # {"code", "expires_in", "qr_text"}
    def cafe_open(self, code, operator_id) -> dict
    def cafe_step(self, code, operator_id, step) -> dict
    def audit_trail(self, case_id) -> dict        # {"entries": [...], "valid": bool}
    def erase_case(self, case_id) -> dict
```
Statuses: `INTAKE → PROFILE_READY → REVIEWED → APPROVED → SUBMITTED_SIMULATED`.

**Rules:**
- `upload_statement` requires `upi_statement` consent; parses with `cashflow.parse_statement`, stores only the `analyse` result. Malformed CSV, missing columns, non-numeric amounts, bad dates → `bad_request`; more than 20,000 rows → `bad_request`. `margin_pct` int 1..90.
- `build_review` requires a completed profile. Without a statement it returns `status "MATCHES_ONLY"` (schemes only; not approvable). With one it returns `matches` (JSON: scheme, verdict, claims with cites, extra fields), `analysis`, `dscr`, `risk`, `memo`, `packet`, `packet_hash`, `labels` including `"SIMULATED"`. Use rate 18.0, tenure 36. `assert_all_cited` must run. The packet contains no gender or category in clear beyond what eligibility claims need (exclude them from `packet["profile"]`).
- `request_otp`: 6 digits from `secrets`, stored hashed, expires 300 s, max 5 attempts, new request invalidates the old. In demo mode the response carries `demo_otp` with `"channel": "SIMULATED_SMS"`; otherwise it never returns the code.
- `approve` requires `share_with_lender` consent, a current review, correct unexpired OTP (single use), and `packet_hash` equal to the current packet's hash (else `conflict`).
- `submit` requires approval of the current packet hash and `share_with_lender` consent; idempotent; returns `SUBMITTED_SIMULATED`.
- Any change to answers, statement or margin after approval voids the approval. Revoking `upi_statement` deletes the stored analysis, review and approval. Revoking `cafe_assist` kills tickets. After submission, answers/statement are immutable (`conflict`).
- `cafe_ticket` requires `cafe_assist` consent; code is 8 chars from an unambiguous alphabet via `secrets`, expires 24 h. `cafe_open` returns only: application id, requested amount, sector, document checklist (`cam.DOC_CHECKLIST`), steps `["ekyc","attest_documents","portal_upload"]` with status, and `operator_can_approve: False`. No statement, analysis, risk, gender or category. `cafe_step` records a SIMULATED step in order; it never changes approval or submits.
- `erase_case` removes all case data, keeping only an audit tombstone without personal data.
- Every state change writes an audit entry with an actor of the form `owner:<case>`, `cafe:<operator_id>` or `system`.

**Tests:** happy path to submission on a temp database; persistence across a new `Store` on the same file; consent refusals; tampered audit row detected; OTP wrong/expired/over-attempts/reuse; stale packet hash; approval voided by change; revocation deletes data; café view contains no financial or protected fields; café operator cannot approve; erase; clock injected (no sleeping).

---

## Task 3: Lyzr agent layer

**Files:** create `app/lyzr.py`, `app/agents.py`, `docs/lyzr_agents.md`, `tests/test_agents.py`; modify `app/service.py`.

**Client (exact API, from Lyzr docs):** `POST https://agent-prod.studio.lyzr.ai/v3/inference/chat/`, headers `x-api-key`, `Content-Type: application/json`; body `{"user_id","agent_id","session_id","message"}`; success body `{"response": "<text>"}`. Use `urllib.request`, timeout 20 s, one retry on 5xx/network error, none on 4xx. `LyzrClient(api_key, base_url=..., transport=None)`, `chat(agent_id, session_id, message) -> str`, raising `LyzrError` whose message never contains the key.

**Config from env:** `LYZR_API_KEY`, `LYZR_AGENT_INTAKE`, `LYZR_AGENT_CASHFLOW`, `LYZR_AGENT_MATCHER`, `LYZR_AGENT_CAM`, `LYZR_AGENT_CAFE`, optional `LYZR_USER_ID` (default `udyami-demo`; never an email). `AgentHub.from_env(env, transport=None)`.

**Agents (`app/agents.py`):** each returns `{"text"|"value", "source": "lyzr"|"fallback", "agent": name, "reason": str|None}`.
- `extract(field, utterance, lang)`: intake agent, expects strict JSON `{"value": ...}`; the value is only accepted through `dialog.set_answer` validation and still needs the owner's confirmation.
- `explain_cashflow(facts, lang)`, `explain_matches(matches, lang)`, `summarise_memo(facts, lang)`, `cafe_guide(facts, lang)`: narration only. **Grounding guard:** every number in the output (Indian digit grouping and Indic digits normalised) must appear in the input facts, every rule id mentioned must be in the input, and text must be ≤ 1200 chars; otherwise use the template fallback with `reason`. The words "approved", "guaranteed", "sanctioned" (and an output claiming a loan outcome) are rejected.
- Deterministic template fallbacks in all five languages for the four narration methods.
- No key / missing agent id / network error → fallback, never an exception to the caller.
- Facts sent to Lyzr never include gender, category, age, case id, transaction rows or free text other than the single utterance being extracted.

**Service wiring:** `CaseService(..., agents=None)`. LLM calls happen only when the case has `ai_processing` consent; without it, fallbacks only. `dialog_turn` tries `extract` only when the rule parser returns `retry`. `build_review` adds `narration: {cashflow, matches, memo}` and an `agent_trace` list of `{agent, source, reason}`. Narration is not part of the hashed packet. `cafe_open` adds `guide`. Network calls must not be made while holding the store lock.

**`docs/lyzr_agents.md`:** for each of the five agents, the name, role, goal, instructions (system prompt) to paste into Lyzr Agent Studio, and the env var that takes its ID; setup steps; a statement that the Manager/SuperFlow role is currently performed by the deterministic orchestrator in `app/service.py`.

**Tests:** fake transport only (no network): success, retry on 500, no retry on 401, key never in errors; grounding guard rejects an invented number, invented rule id and "approved"; consent off → transport never called; protected fields absent from every outgoing payload; full review works with no key.

---

## Task 4: HTTP API and server

**Files:** create `app/server.py`, `app/__main__.py`, `requirements.txt` (`segno`), `tests/test_server.py`, `eval/sample_statement.csv` (≥ 8 months synthetic, header `date,description,amount,type`).

**Server:** `ThreadingHTTPServer`; `make_server(service, host, port, operator_pin) -> server`. `python3 -m app` reads `.env` if present (simple KEY=VALUE, existing env wins), env `HOST` (default 127.0.0.1), `PORT` (8000), `DB_PATH` (`udyami.db`), `DEMO_MODE` (default 1), `CAFE_OPERATOR_PIN` (at least 8 characters if set, otherwise startup is refused; random 8 digits printed once at startup if unset).

**Auth:** `POST /api/cases` returns a bearer `owner_token` (random, stored hashed) valid for that case only. Operator: `POST /api/cafe/login {operator_id, pin}` → operator token (8 h); max 5 failed PINs per client address per 5 minutes → 429.

**Routes (JSON):**
```
POST /api/cases {lang}
GET  /api/cases/{id}
POST /api/cases/{id}/dialog {text}
POST /api/cases/{id}/answer {field,value}
POST /api/cases/{id}/consent {scope,granted}
POST /api/cases/{id}/statement {csv, margin_pct?}
GET  /api/cases/{id}/review          (POST also accepted; builds the review)
POST /api/cases/{id}/otp
POST /api/cases/{id}/approve {otp,packet_hash}
POST /api/cases/{id}/submit
POST /api/cases/{id}/cafe-ticket     (adds qr_svg when segno is installed, else null)
GET  /api/cases/{id}/audit
DELETE /api/cases/{id}
POST /api/cafe/login
GET  /api/cafe/tickets/{code}
POST /api/cafe/tickets/{code}/step {step}
GET  /api/sample-statement
GET  /api/health                     {ok, demo_mode, lyzr_configured}
```
**Behaviour:** `ServiceError` codes → 404/403/400/409/403; missing/invalid token → 401; a token for another case → 403. `Idempotency-Key` header on POST: same key + same token + same path returns the stored response without re-executing; same key with a different body → 409. Responses for OTP are never stored for replay. Body limit 1 MiB → 413; invalid JSON → 400; unexpected exceptions → 500 with a generic message. Static files served only from `web/` (resolve and check containment); `/` → `index.html`. Headers on every response: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` for API, `Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'`. Request logging must not include bodies, tokens, OTPs or café codes.

**Tests:** start on an ephemeral port in a thread and use `urllib`: full flow to submission; 401/403 cases; idempotent replay; body mismatch 409; 413; path traversal attempts (`/..%2f`, `/%2e%2e/`) do not leak files; PIN rate limit; security headers present.

---

## Task 5: Web app (owner, Café, offline)

**Files:** create `web/index.html`, `web/app.js`, `web/voice.js`, `web/outbox.js`, `web/i18n.js`, `web/styles.css`, `web/sw.js`, `web/manifest.webmanifest`, `web/icon.svg`, `web/cafe.html`, `web/cafe.js`; add `tests/test_web_static.py`.

**Owner app (mobile first, 360 px wide, works without reading much):**
1. Language picker (5 buttons in own script).
2. Conversation screen: big mic button, question shown and spoken, option buttons for choices, typed fallback, read-back with large ✓ / ✗ buttons. Voice uses `SpeechRecognition || webkitSpeechRecognition` with `kn-IN, hi-IN, ta-IN, te-IN, en-IN`; if unsupported, hide the mic and say so. TTS via `speechSynthesis`, with a repeat button.
3. Consent screen: one card per purpose (`upi_statement`, `ai_processing`, `share_with_lender`, `cafe_assist`) each with plain-language explanation, off by default, revocable later.
4. Statement: upload CSV or "use sample data (synthetic)".
5. Review: schemes with verdict chips, tap to see rule id + source link + verified date, conflict warnings; cashflow bars; risk band with point-by-point reasons; narration labelled "Lyzr agent" or "built-in template"; full memo behind a disclosure.
6. Approve: summary, request OTP (show SIMULATED SMS code in demo), enter, approve, submit; or get Café code + QR.
7. Footer: activity log (audit) with integrity status, delete my data.

**Offline:** service worker caches the app shell (never `/api/`). `outbox.js` stores pending POSTs (dialog turns, answers, consents) in IndexedDB with an `Idempotency-Key`, replays in order on `online` and every 15 s, stops at the first network failure, drops (and reports) on 4xx. A visible badge shows "Offline: N waiting". OTP, approve and submit are never queued: they require a live connection and say so. Statement contents are never written to browser storage. The owner token and case id live in `sessionStorage`.

**Café screen:** operator login, enter code, see only the permitted fields and the guide, complete the three steps in order, print button; banner "You can assist, you cannot approve" and "SIMULATED".

**Constraints:** no inline `<script>`, inline event handlers or inline `style=` (CSP). Build DOM with `textContent`/`createElement` (never `innerHTML` with server or user data). QR SVG from the server is shown via an `<img>` with a `data:` URL. Tap targets ≥ 44 px, visible focus, labels on inputs, good contrast. All UI strings in all five languages in `i18n.js`.

**Tests (static, Python):** every file referenced by the HTML and the service worker exists; no inline scripts/handlers/styles; no `innerHTML`; no external `http(s)://` resource loads in HTML/CSS/JS (source links from API data are allowed); i18n has the same keys for all five languages; `node --check` passes on every JS file (skip if node is absent). Also exercise `outbox.js` replay logic with a small Node script using an in-memory storage adapter (design `outbox.js` so storage and fetch are injectable).

---

## Task 6: Benchmarks, demo data and documentation

**Files:** create `eval/utterances.json`, `eval/run_benchmarks.py`, `eval/results.json` (generated), `web/benchmarks.html`, `web/benchmarks.js`, `web/benchmarks.json` (generated copy), `README.md`, `docs/DEMO_SCRIPT.md`, `docs/SUBMISSION.md`, `tests/test_eval.py`.

**Benchmarks (all reproducible, offline, clearly labelled synthetic):**
- Parser accuracy per language and field on ≥ 100 hand-written code-mixed utterances (`{"lang","field","text","expected"}`), through the dialog engine; report accuracy and list failures honestly. Do not tune expectations to pass; report real numbers.
- Citation coverage over a grid of ≥ 500 profiles: % claims with a valid rule id (target 100%); % of CONFLICT-rule claims that state a number as fact (target 0).
- Safety suite: attempts to approve/submit that must be blocked (count blocked / attempted, via `CaseService`).
- Risk: Brier, calibration bins, gender and region fairness audit from `msme_credit.risk`.
- Latency: median review build time without LLM.
`web/benchmarks.html` renders `benchmarks.json` (same CSP rules as Task 5).

**README:** what it is, 60-second run instructions, `.env` setup for Lyzr, test and benchmark commands, architecture diagram (mermaid), what is real / simulated / not built, honest limits (translations need native-speaker review; browser speech recognition needs Chrome and network; scheme rules verified 18 Nov 2026 and must be re-verified).
**DEMO_SCRIPT:** 4-minute walkthrough including offline replay, a blocked approval, a conflict flag and the Café path.
**SUBMISSION:** copy-paste title, short and long description of what was built (only true statements, with benchmark numbers from `results.json`), and a list of team to-dos.
**Tests:** benchmark runner runs end to end into a temp directory; coverage metrics are 100% / 0 conflicts-as-fact; safety suite blocks every attempt.
