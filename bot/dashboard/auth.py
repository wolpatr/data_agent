"""Signed session cookies, login CSRF, credential check and security headers.

Uses only the standard library (hmac/hashlib/base64) so no extra dependency is
needed.  The signing key is loaded from the private config (jwt_secret_key or
a dedicated dashboard secret) or the environment; secrets are never rendered.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from fastapi import Request

SESSION_COOKIE = "da_dashboard_session"
LOGIN_CSRF_COOKIE = "da_dashboard_login_csrf"
SESSION_TTL_SECONDS = 12 * 60 * 60
LOGIN_CSRF_TTL_SECONDS = 60 * 60

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _sign(secret: str, data: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).hexdigest()


def _encode_signed(secret: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64encode(raw)
    return f"{body}.{_sign(secret, body.encode('ascii'))}"


def _decode_signed(secret: str, token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    body, signature = token.rsplit(".", 1)
    try:
        body_bytes = body.encode("ascii")
        signature_bytes = signature.encode("ascii")
    except UnicodeEncodeError:
        return None
    expected = _sign(secret, body_bytes)
    if not hmac.compare_digest(signature_bytes, expected.encode("ascii")):
        return None
    try:
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def create_session(username: str, secret: str, *, ttl: int = SESSION_TTL_SECONDS, now: float | None = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = {
        "u": username,
        "iat": issued,
        "exp": issued + ttl,
        "csrf": secrets.token_urlsafe(24),
    }
    return _encode_signed(secret, payload)


def verify_session(token: str | None, secret: str, *, now: float | None = None) -> dict[str, Any] | None:
    payload = _decode_signed(secret, token)
    if not payload:
        return None
    current = int(now if now is not None else time.time())
    try:
        expires = int(payload.get("exp", 0))
    except (TypeError, ValueError):
        return None
    if expires <= current or not payload.get("u") or not payload.get("csrf"):
        return None
    return payload


def create_login_csrf(secret: str, *, now: float | None = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = {"n": secrets.token_urlsafe(18), "iat": issued, "exp": issued + LOGIN_CSRF_TTL_SECONDS}
    return _encode_signed(secret, payload)


def verify_login_csrf(token: str | None, secret: str, *, now: float | None = None) -> bool:
    if not token:
        return False
    payload = _decode_signed(secret, token)
    if not payload or not payload.get("n"):
        return False
    try:
        expires = int(payload.get("exp", 0))
    except (TypeError, ValueError):
        return False
    current = int(now if now is not None else time.time())
    return expires > current


def credentials_valid(username: str, password: str, expected_username: str, expected_password: str) -> bool:
    if not expected_username or not expected_password:
        return False
    user_ok = hmac.compare_digest(str(username).encode("utf-8"), expected_username.encode("utf-8"))
    pass_ok = hmac.compare_digest(str(password).encode("utf-8"), expected_password.encode("utf-8"))
    return user_ok and pass_ok


def csrf_valid(form_token: Any, session: dict[str, Any] | None) -> bool:
    if not form_token or not session:
        return False
    expected = session.get("csrf")
    if not isinstance(expected, str) or not expected:
        return False
    return hmac.compare_digest(str(form_token).encode("utf-8"), expected.encode("utf-8"))


def secure_cookies_for_request(request: Request, configured: bool | None) -> bool:
    if configured is not None:
        return configured
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def set_session_cookie(response: Any, token: str, *, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Any, *, secure: bool) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=secure, httponly=True, samesite="strict")


def apply_security_headers(response: Any, *, cache_control: str | None = "no-store") -> None:
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    if cache_control:
        response.headers.setdefault("Cache-Control", cache_control)
