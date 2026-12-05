"""Granular consent + approval bound to an exact packet hash + hash-chained audit log."""
import hashlib, json, time

SCOPES = {"upi_statement", "identity_docs", "business_profile", "share_with_lender", "cafe_assist", "ai_processing"}


class ConsentError(PermissionError): pass


def packet_hash(packet: dict) -> str:
    return hashlib.sha256(json.dumps(packet, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class AuditLog:
    def __init__(self):
        self.rows, self._prev = [], "0" * 64

    def add(self, actor, action, detail=None):
        row = {"ts": time.time(), "actor": actor, "action": action, "detail": detail or {}, "prev": self._prev}
        row["hash"] = hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()
        self._prev = row["hash"]; self.rows.append(row)

    def verify(self):
        prev = "0" * 64
        for r in self.rows:
            body = {k: v for k, v in r.items() if k != "hash"}
            if r["prev"] != prev or hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest() != r["hash"]:
                return False
            prev = r["hash"]
        return True


class ConsentRegistry:
    def __init__(self, owner_id, audit: AuditLog):
        self.owner, self.audit, self._g = owner_id, audit, {}

    def grant(self, scope, purpose, ttl_s=3600, now=None):
        if scope not in SCOPES: raise ValueError(scope)
        now = now or time.time()
        self._g[scope] = {"purpose": purpose, "expires": now + ttl_s}
        self.audit.add(f"owner:{self.owner}", "CONSENT_GRANTED", {"scope": scope, "purpose": purpose})

    def revoke(self, scope):
        self._g.pop(scope, None); self.audit.add(f"owner:{self.owner}", "CONSENT_REVOKED", {"scope": scope})

    def require(self, scope, now=None):
        g = self._g.get(scope)
        if not g or g["expires"] < (now or time.time()):
            self.audit.add("system", "CONSENT_DENIED", {"scope": scope})
            raise ConsentError(f"no valid consent for '{scope}'")
        return g


class ApprovalGate:
    """Agents can prepare; submission needs the OWNER's approval of this exact packet (hash-bound)."""

    def __init__(self, owner_id, audit: AuditLog):
        self.owner, self.audit, self._approved = owner_id, audit, set()

    def owner_approves(self, packet: dict, actor: str, otp_ok: bool):
        if actor != f"owner:{self.owner}":
            raise PermissionError("only the entrepreneur can approve (agents, agents-of-agents, Cafe operators cannot)")
        if not otp_ok: raise PermissionError("OTP / voice-PIN confirmation required")
        h = packet_hash(packet); self._approved.add(h)
        self.audit.add(actor, "APPLICATION_APPROVED", {"packet_hash": h})
        return h

    def submit(self, packet: dict, channel: str, consents: ConsentRegistry):
        consents.require("share_with_lender")
        h = packet_hash(packet)
        if h not in self._approved:
            self.audit.add("system", "SUBMIT_BLOCKED", {"packet_hash": h})
            raise PermissionError("packet changed or not approved by owner")
        self.audit.add("system", "SUBMITTED", {"channel": channel, "packet_hash": h, "mode": "SIMULATED"})
        return {"status": "SUBMITTED_SIMULATED", "packet_hash": h, "channel": channel}
