"""Cookie and CSRF helpers for the user-product browser session."""

from __future__ import annotations

import hmac
import os
import secrets

from fastapi import HTTPException, Request, Response

USER_SESSION_COOKIE = "rja_user_session"
USER_CSRF_COOKIE = "rja_user_csrf"


def cookie_secure(request: Request) -> bool:
    configured = (os.getenv("USER_SESSION_COOKIE_SECURE") or "").strip().lower()
    if configured in {"1", "true", "yes", "on"}:
        return True
    if configured in {"0", "false", "no", "off"}:
        return False
    return request.url.scheme == "https"


def set_browser_session(response: Response, *, raw_session: str, ttl_hours: int, secure: bool) -> str:
    """Set opaque HttpOnly session plus a readable same-origin CSRF nonce."""
    max_age = ttl_hours * 3600
    csrf = secrets.token_urlsafe(32)
    response.set_cookie(USER_SESSION_COOKIE, raw_session, max_age=max_age, expires=max_age,
                        path="/", httponly=True, secure=secure, samesite="lax")
    response.set_cookie(USER_CSRF_COOKIE, csrf, max_age=max_age, expires=max_age,
                        path="/", httponly=False, secure=secure, samesite="lax")
    return csrf


def clear_browser_session(response: Response, *, secure: bool) -> None:
    for cookie in (USER_SESSION_COOKIE, USER_CSRF_COOKIE):
        response.delete_cookie(cookie, path="/", secure=secure, samesite="lax")


def require_csrf(request: Request) -> None:
    cookie = request.cookies.get(USER_CSRF_COOKIE) or ""
    provided = request.headers.get("X-CSRF-Token") or ""
    # Bytes, because compare_digest raises on text that is not ASCII.
    if not cookie or not provided or not hmac.compare_digest(cookie.encode(), provided.encode()):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
