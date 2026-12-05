"""Minimal Lyzr Agent Studio chat client (stdlib only).

The API key is held only to be sent in the `x-api-key` header: it never appears in an error, and redirects are not
followed, so it cannot be forwarded to another host.
"""
import http.client
import json
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://agent-prod.studio.lyzr.ai"
CHAT_PATH = "/v3/inference/chat/"
DEFAULT_USER_ID = "udyami-demo"
TIMEOUT_S = 20
ATTEMPTS = 2                      # one retry, on 5xx or a network error only
DEADLINE_S = 30                   # for one chat() including its retry
MAX_RESPONSE_BYTES = 1_000_000


class LyzrError(Exception):
    """A chat call failed. The message never contains the key, the request or the response body."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urllib_transport(url, headers, body, timeout):
    """(status, body bytes). Raises OSError or HTTPException when no response arrives."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, b""


class LyzrClient:
    def __init__(self, api_key, base_url=DEFAULT_BASE_URL, transport=None, user_id=DEFAULT_USER_ID):
        self._key, self._url = api_key, base_url.rstrip("/") + CHAT_PATH
        self._transport, self._user_id = transport or _urllib_transport, user_id

    def chat(self, agent_id, session_id, message, timeout=TIMEOUT_S, attempts=ATTEMPTS) -> str:
        body = json.dumps({"user_id": self._user_id, "agent_id": agent_id, "session_id": session_id,
                           "message": message}).encode()
        headers = {"x-api-key": self._key, "Content-Type": "application/json"}
        deadline, failure = time.monotonic() + DEADLINE_S, "deadline passed"
        for _ in range(attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                status, raw = self._transport(self._url, headers, body, min(timeout, remaining))
            except (OSError, http.client.HTTPException):
                failure = "network error"
                continue
            except Exception:                 # e.g. an invalid header value, whose message would quote the key
                failure = "the request could not be sent"
                break
            if status >= 500:
                failure = f"HTTP {status}"
                continue
            if not 200 <= status < 300:
                failure = f"HTTP {status}"
                break
            try:
                text = json.loads(raw)["response"]
            except (ValueError, KeyError, TypeError, RecursionError):
                text = None
            if isinstance(text, str):
                return text
            failure = "unexpected response body"
            break
        raise LyzrError(f"Lyzr call failed: {failure}")      # outside `except`: no chained context
