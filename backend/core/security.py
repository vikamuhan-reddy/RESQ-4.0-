"""
RESQ access control: operator login, per-call caller tokens, rate limits and daily caps.
The caller page is public; everything an operator can see or do needs a login.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import date
from typing import Optional

from fastapi import HTTPException, Request

from backend.core.persistence import db_engine

COOKIE = "resq_session"
SESSION_HOURS = 12
# A random secret means everyone logs in again after a restart; set SESSION_SECRET to keep sessions
_SECRET = (os.getenv("SESSION_SECRET") or secrets.token_hex(32)).encode()
_generated_password: Optional[str] = None

MAX_STATEMENT_CHARS = 1500
MAX_STATEMENTS_PER_CALL = 60


# ----------------- Operator login -----------------

def operator_password() -> str:
    """OPERATOR_PASSWORD, or a random one for this run (printed once) so the dashboard is never left open."""
    global _generated_password
    configured = os.getenv("OPERATOR_PASSWORD")
    if configured:
        return configured
    if not _generated_password:
        _generated_password = secrets.token_urlsafe(9)
        print(f"[security] OPERATOR_PASSWORD is not set. Operator password for this run: {_generated_password}")
    return _generated_password


def check_password(password: str) -> bool:
    return hmac.compare_digest((password or "").encode(), operator_password().encode())


def make_session(name: str) -> str:
    payload = f"{base64.urlsafe_b64encode(name.encode()).decode()}.{int(time.time()) + SESSION_HOURS * 3600}"
    return f"{payload}.{hmac.new(_SECRET, payload.encode(), hashlib.sha256).hexdigest()}"


def read_session(value: Optional[str]) -> Optional[str]:
    """The operator name in a valid, unexpired session cookie; None otherwise."""
    try:
        name_b64, expires, sig = (value or "").split(".")
        payload = f"{name_b64}.{expires}"
        if not hmac.compare_digest(sig, hmac.new(_SECRET, payload.encode(), hashlib.sha256).hexdigest()):
            return None
        if int(expires) < time.time():
            return None
        return base64.urlsafe_b64decode(name_b64.encode()).decode()
    except Exception:
        return None


def operator_from(conn) -> Optional[str]:
    """Works for both HTTP requests and WebSockets (both carry cookies)."""
    return read_session(conn.cookies.get(COOKIE))


def require_operator(request: Request) -> str:
    name = operator_from(request)
    if not name:
        raise HTTPException(status_code=401, detail="Operator login required")
    return name


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


# ----------------- Caller tokens -----------------

def new_caller_token() -> str:
    return secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def caller_token_ok(incident_id: str, token: Optional[str]) -> bool:
    stored = db_engine.get_caller_token_hash(incident_id)
    return bool(stored and token and hmac.compare_digest(stored, hash_token(token)))


def require_caller(incident_id: str, token: Optional[str]):
    if not caller_token_ok(incident_id, token):
        raise HTTPException(status_code=403, detail="This call link is not valid")


# ----------------- Rate limits and daily caps -----------------

def client_ip(conn) -> str:
    """The caller's address. Forwarded headers are trusted only from a local proxy (the tunnel) or with TRUST_PROXY=1."""
    host = conn.client.host if conn.client else "unknown"
    if host in ("127.0.0.1", "::1", "localhost") or os.getenv("TRUST_PROXY") == "1":
        forwarded = conn.headers.get("cf-connecting-ip") or conn.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return host


LIMITS = {  # bucket: (requests, per seconds), per address
    "new_call": (int(os.getenv("LIMIT_NEW_CALLS_PER_10MIN", "6")), 600),
    "statement": (40, 60),
    "transcribe": (30, 60),
    "login": (10, 600),
    "live": (6, 600),
}


class RateLimiter:
    # ponytail: in-memory, one process; move to Redis if RESQ ever runs on several servers
    def __init__(self):
        self.hits = defaultdict(deque)

    def check(self, bucket: str, key: str, limit: int, window_s: float):
        if os.getenv("RATE_LIMITS", "on") == "off":
            return
        now = time.monotonic()
        q = self.hits[(bucket, key)]
        while q and now - q[0] > window_s:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(status_code=429, detail="Too many requests. Please wait a moment and try again.")
        q.append(now)


limiter = RateLimiter()


def rate_limit(bucket: str, conn):
    count, window = LIMITS[bucket]
    limiter.check(bucket, client_ip(conn), count, window)


CAPS = {
    "calls": int(os.getenv("DAILY_MAX_CALLS", "300")),
    "telegram": int(os.getenv("DAILY_MAX_TELEGRAM", "500")),
    "ai": int(os.getenv("DAILY_MAX_AI_CALLS", "2000")),
}


class DailyCap:
    def __init__(self):
        self.day = None
        self.counts = defaultdict(int)

    def take(self, name: str) -> bool:
        """Counts one use; False once today's cap is reached."""
        today = date.today()
        if today != self.day:
            self.day, self.counts = today, defaultdict(int)
        if self.counts[name] >= CAPS[name]:
            return False
        self.counts[name] += 1
        return True


daily = DailyCap()
