"""SQLite persistence: one connection, one lock, parameterised SQL only.

Holds dialog state, the derived cashflow analysis (never the statement itself), consents, a hash-chained audit log
per case, hashed OTPs, café codes and bearer tokens, approvals and idempotency keys.
"""
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from msme_credit.consent import SCOPES, ConsentError

GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (case_id TEXT PRIMARY KEY, app_id TEXT NOT NULL, state TEXT NOT NULL,
    status TEXT NOT NULL, analysis TEXT, review TEXT, submission TEXT, cafe_steps INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS consents (case_id TEXT NOT NULL, scope TEXT NOT NULL, purpose TEXT NOT NULL,
    expires REAL NOT NULL, PRIMARY KEY (case_id, scope));
CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL, ts REAL NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS audit_case ON audit (case_id, seq);
CREATE TABLE IF NOT EXISTS otps (case_id TEXT PRIMARY KEY, salt TEXT NOT NULL, otp_hash TEXT NOT NULL,
    expires REAL NOT NULL, attempts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS otp_events (case_id TEXT NOT NULL, kind TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS approvals (case_id TEXT PRIMARY KEY, packet_hash TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (code_hash TEXT PRIMARY KEY, case_id TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS idempotency (scope TEXT NOT NULL, key TEXT NOT NULL, case_id TEXT NOT NULL,
    body_hash TEXT NOT NULL, status INTEGER NOT NULL, response TEXT NOT NULL, created REAL NOT NULL,
    PRIMARY KEY (scope, key));
CREATE TABLE IF NOT EXISTS tokens (token_hash TEXT PRIMARY KEY, role TEXT NOT NULL, case_id TEXT NOT NULL,
    operator_id TEXT NOT NULL, expires REAL);
"""

# Everything that erasing a case removes. Add any new per-case table here.
ERASE = tuple(f"DELETE FROM {t} WHERE case_id = ?"
              for t in ("cases", "consents", "audit", "otps", "otp_events", "approvals", "tickets", "idempotency",
                        "tokens"))

JSON_COLUMNS = ("state", "analysis", "review", "submission")


def _dump(value):
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _row_hash(case_id, ts, actor, action, detail, prev) -> str:
    body = json.dumps([case_id, ts, actor, action, detail, prev], default=repr)
    return hashlib.sha256(body.encode()).hexdigest()


class Store:
    def __init__(self, path: str):
        self._lock = threading.RLock()
        self._depth = 0
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA secure_delete = ON")        # erased and revoked data is overwritten
        self._db.executescript(SCHEMA)

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def transaction(self, commit_on=()):
        """Hold the lock for one atomic read-modify-write. Nested calls join the outer transaction.

        `commit_on`: deliberate refusals whose writes (attempt counts, audit rows) must still be kept.
        """
        with self._lock:
            if self._depth:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            self._depth = 1
            keep = False
            try:
                yield
                keep = True
            except commit_on:
                keep = True
                raise
            finally:
                self._depth = 0
                try:
                    if keep:
                        self._db.execute("COMMIT")
                finally:
                    # still open: refused work, or a COMMIT that failed (e.g. database is locked)
                    if self._db.in_transaction:
                        self._db.execute("ROLLBACK")

    def _all(self, sql, *args):
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _one(self, sql, *args):
        rows = self._all(sql, *args)
        return rows[0] if rows else None

    # ---- cases

    def insert_case(self, case_id, app_id, state, status):
        self._all("INSERT INTO cases (case_id, app_id, state, status, cafe_steps) VALUES (?, ?, ?, ?, 0)",
                  case_id, app_id, _dump(state), status)

    def get_case(self, case_id):
        row = self._one("SELECT * FROM cases WHERE case_id = ?", case_id)
        if row is None:
            return None
        case = dict(row)
        for column in JSON_COLUMNS:
            case[column] = None if case[column] is None else json.loads(case[column])
        return case

    def save_case(self, case):
        self._all("UPDATE cases SET state = ?, status = ?, analysis = ?, review = ?, submission = ?, cafe_steps = ? "
                  "WHERE case_id = ?",
                  _dump(case["state"]), case["status"], _dump(case["analysis"]), _dump(case["review"]),
                  _dump(case["submission"]), case["cafe_steps"], case["case_id"])

    def erase(self, case_id):
        with self.transaction():
            for sql in ERASE:
                self._all(sql, case_id)

    # ---- consent and audit objects

    def consents(self, case_id, clock=time.time):
        return StoreConsents(self, case_id, clock)

    def audit(self, case_id, clock=time.time):
        return StoreAudit(self, case_id, clock)

    # ---- OTPs (one live code per case)

    def put_otp(self, case_id, salt, otp_hash, expires):
        self._all("INSERT OR REPLACE INTO otps VALUES (?, ?, ?, ?, 0)", case_id, salt, otp_hash, expires)

    def get_otp(self, case_id):
        return self._one("SELECT * FROM otps WHERE case_id = ?", case_id)

    def count_otp_attempt(self, case_id):
        self._all("UPDATE otps SET attempts = attempts + 1 WHERE case_id = ?", case_id)

    def delete_otp(self, case_id):
        self._all("DELETE FROM otps WHERE case_id = ?", case_id)

    # OTP history outlives each code, so asking for a new one does not reset the limits

    def add_otp_event(self, case_id, kind, ts):
        self._all("INSERT INTO otp_events VALUES (?, ?, ?)", case_id, kind, ts)

    def count_otp_events(self, case_id, kind, after):
        return self._one("SELECT COUNT(*) FROM otp_events WHERE case_id = ? AND kind = ? AND ts > ?",
                         case_id, kind, after)[0]

    def clear_otp_events(self, case_id, kind):
        self._all("DELETE FROM otp_events WHERE case_id = ? AND kind = ?", case_id, kind)

    # ---- approvals

    def put_approval(self, case_id, packet_hash, ts):
        self._all("INSERT OR REPLACE INTO approvals VALUES (?, ?, ?)", case_id, packet_hash, ts)

    def get_approval(self, case_id):
        row = self._one("SELECT packet_hash FROM approvals WHERE case_id = ?", case_id)
        return row["packet_hash"] if row else None

    def delete_approval(self, case_id):
        self._all("DELETE FROM approvals WHERE case_id = ?", case_id)

    # ---- café tickets

    def put_ticket(self, code_hash, case_id, expires):
        self._all("INSERT INTO tickets VALUES (?, ?, ?)", code_hash, case_id, expires)

    def get_ticket(self, code_hash):
        return self._one("SELECT * FROM tickets WHERE code_hash = ?", code_hash)

    def delete_tickets(self, case_id):
        self._all("DELETE FROM tickets WHERE case_id = ?", case_id)

    # ---- bearer tokens (for the HTTP layer): only hashes are kept

    def put_token(self, token_hash, role, case_id="", operator_id="", expires=None):
        """An owner token belongs to one case; an operator token has no case but expires."""
        self._all("INSERT INTO tokens VALUES (?, ?, ?, ?, ?)", token_hash, role, case_id, operator_id, expires)

    def get_token(self, token_hash):
        return self._one("SELECT * FROM tokens WHERE token_hash = ?", token_hash)

    def delete_expired_tokens(self, now):
        self._all("DELETE FROM tokens WHERE expires <= ?", now)

    # ---- idempotency keys (for the HTTP layer)

    def idem_get(self, scope, key):
        row = self._one("SELECT body_hash, status, response FROM idempotency WHERE scope = ? AND key = ?", scope, key)
        if row is None:
            return None
        return {"body_hash": row["body_hash"], "status": row["status"], "response": json.loads(row["response"])}

    def idem_put(self, scope, key, case_id, body_hash, status, response, now):
        self._all("INSERT OR REPLACE INTO idempotency VALUES (?, ?, ?, ?, ?, ?, ?)",
                  scope, key, case_id, body_hash, status, _dump(response), now)

    def delete_financial_idempotency(self, case_id):
        """Stored replies that repeat the analysis. Others stay, so a late retry cannot, say, re-grant a consent."""
        self._all("DELETE FROM idempotency WHERE case_id = ? AND (scope LIKE '%/statement' OR scope LIKE '%/review')",
                  case_id)


class StoreConsents:
    """Same surface as msme_credit.consent.ConsentRegistry, kept in the database."""

    def __init__(self, store, case_id, clock):
        self.store, self.owner, self.clock = store, case_id, clock
        self.audit = store.audit(case_id, clock)

    def grant(self, scope, purpose, ttl_s=3600, now=None):
        if scope not in SCOPES:
            raise ValueError(scope)
        now = self.clock() if now is None else now
        with self.store.transaction():
            self.store._all("INSERT OR REPLACE INTO consents VALUES (?, ?, ?, ?)",
                            self.owner, scope, purpose, now + ttl_s)
            self.audit.add(f"owner:{self.owner}", "CONSENT_GRANTED", {"scope": scope, "purpose": purpose})

    def revoke(self, scope):
        with self.store.transaction():
            self.store._all("DELETE FROM consents WHERE case_id = ? AND scope = ?", self.owner, scope)
            self.audit.add(f"owner:{self.owner}", "CONSENT_REVOKED", {"scope": scope})

    def active(self, scope, now=None):
        """The live grant, or None. Does not write to the audit log."""
        now = self.clock() if now is None else now
        row = self.store._one("SELECT purpose, expires FROM consents WHERE case_id = ? AND scope = ?",
                              self.owner, scope)
        return dict(row) if row and row["expires"] > now else None

    def require(self, scope, now=None):
        grant = self.active(scope, now)
        if grant is None:
            self.audit.add("system", "CONSENT_DENIED", {"scope": scope})
            raise ConsentError(f"no valid consent for '{scope}'")
        return grant


class StoreAudit:
    """Same surface as msme_credit.consent.AuditLog: one hash chain per case."""

    def __init__(self, store, case_id, clock):
        self.store, self.case_id, self.clock = store, case_id, clock

    def add(self, actor, action, detail=None):
        with self.store.transaction():
            last = self.store._one("SELECT hash FROM audit WHERE case_id = ? ORDER BY seq DESC LIMIT 1", self.case_id)
            prev = last["hash"] if last else GENESIS
            ts, text = float(self.clock()), json.dumps(detail or {}, sort_keys=True, ensure_ascii=False)
            self.store._all("INSERT INTO audit (case_id, ts, actor, action, detail, prev, hash) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            self.case_id, ts, actor, action, text, prev,
                            _row_hash(self.case_id, ts, actor, action, text, prev))

    def _raw(self):
        return self.store._all("SELECT ts, actor, action, detail, prev, hash FROM audit WHERE case_id = ? "
                               "ORDER BY seq", self.case_id)

    @property
    def rows(self):
        rows = []
        for r in self._raw():
            row = dict(r)
            try:
                row["detail"] = json.loads(row["detail"])
            except (TypeError, ValueError):
                pass                                    # edited by hand: show as is, verify() reports it
            rows.append(row)
        return rows

    def verify(self) -> bool:
        prev = GENESIS
        for r in self._raw():
            expected = _row_hash(self.case_id, r["ts"], r["actor"], r["action"], r["detail"], r["prev"])
            if r["prev"] != prev or r["hash"] != expected:
                return False
            prev = r["hash"]
        return True
