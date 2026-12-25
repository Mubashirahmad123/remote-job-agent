"""Versioned authentication routes for the PostgreSQL-backed user product."""

from __future__ import annotations

import os

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError

from api.ratelimit import RateLimiter, client_ip
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import (
    InvalidAccountToken, VERIFY_EMAIL, authenticate_account, find_account_workspace,
    hash_password, issue_session, off_loop, password_unchanged, resolve_session, revoke_account_sessions,
    reset_password, verify_email,
)
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database
from api.user_product.email import LifecycleEmailSender, get_lifecycle_email_sender
from api.user_product.email_outbox import (
    deliver_workspace_lifecycle_emails,
    enqueue_lifecycle_email,
)
from api.user_product.schemas import (
    LoginRequest, PasswordResetConfirmRequest, PasswordResetRequest, SignUpRequest, VerifyEmailRequest,
)
from api.user_product.security import (
    USER_SESSION_COOKIE, clear_browser_session, cookie_secure, require_csrf, set_browser_session,
)

router = APIRouter(prefix="/api/user/v1/auth", tags=["user-auth"])
_login_limiter = RateLimiter(limit=8, window_seconds=600)
_signup_limiter = RateLimiter(limit=4, window_seconds=3600)
# One address may not try many accounts, or have us email many strangers. Higher
# than the limits above, because an office or mobile network shares one address.
_login_ip_limiter = RateLimiter(limit=60, window_seconds=600)
_signup_ip_limiter = RateLimiter(limit=20, window_seconds=3600)


def _session_ttl_hours() -> int:
    try:
        value = int(os.getenv("USER_SESSION_TTL_HOURS", "168"))
    except ValueError:
        value = 168
    return min(max(value, 1), 24 * 31)


def _rate_limit(
    limiter: RateLimiter, ip_limiter: RateLimiter, request: Request, email: str
) -> None:
    address = client_ip(request)
    for budget, key in ((limiter, f"{address}:{email}"), (ip_limiter, address)):
        decision = budget.allow(key)
        if not decision.allowed:
            raise HTTPException(status_code=429, detail="Too many attempts", headers={"Retry-After": str(decision.retry_after)})


@router.post("/signup", status_code=status.HTTP_202_ACCEPTED)
async def signup(
    body: SignUpRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    database: UserDatabase = Depends(get_user_database),
    email_sender: LifecycleEmailSender = Depends(get_lifecycle_email_sender),
) -> dict:
    """Create an unverified account and deliver a single-use verification token.

    The response is deliberately identical for an already registered email to
    avoid turning this endpoint into an account-discovery oracle.
    """
    _rate_limit(_signup_limiter, _signup_ip_limiter, request, body.email)
    # Hashed for every request: doing it only for new emails would show which exist.
    password_hash = await off_loop(hash_password, body.password)
    workspace_id = None
    try:
        async with database.transaction() as session:
            existing = await find_account_workspace(session, email=body.email)
            if existing is None:
                account, workspace = await create_account_workspace(
                    session, email=body.email, password_hash=password_hash
                )
                await enqueue_lifecycle_email(
                    session,
                    account_id=account.id,
                    workspace_id=workspace.id,
                    purpose=VERIFY_EMAIL,
                )
                workspace_id = workspace.id
    except IntegrityError:
        # A concurrent sign-up won. Return the same anti-enumeration response.
        pass
    if workspace_id is not None:
        # After the answer, for the same reason as in the password reset below.
        background_tasks.add_task(
            deliver_workspace_lifecycle_emails, database, email_sender, workspace_id=workspace_id
        )
    return {"data": {"accepted": True}}


@router.post("/verify-email")
async def verify_email_route(
    body: VerifyEmailRequest, database: UserDatabase = Depends(get_user_database)
) -> dict:
    try:
        async with database.transaction() as session:
            account = await verify_email(session, raw_token=body.token)
    except InvalidAccountToken as exc:
        raise HTTPException(status_code=400, detail="Invalid or expired verification link") from exc
    return {"data": {"email": account.email, "verified": True}}


@router.post("/password-reset", status_code=status.HTTP_202_ACCEPTED)
async def request_password_reset(
    body: PasswordResetRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    database: UserDatabase = Depends(get_user_database),
    email_sender: LifecycleEmailSender = Depends(get_lifecycle_email_sender),
) -> dict:
    """Issue reset email without revealing whether an account exists."""
    _rate_limit(_signup_limiter, _signup_ip_limiter, request, body.email)
    workspace_id = None
    try:
        async with database.transaction() as session:
            found = await find_account_workspace(session, email=body.email)
            if found is not None:
                account, workspace = found
                await enqueue_lifecycle_email(
                    session,
                    account_id=account.id,
                    workspace_id=workspace.id,
                    purpose="reset_password",
                )
                workspace_id = workspace.id
    except IntegrityError:
        workspace_id = None  # the account was deleted meanwhile; answer as for no account
    if workspace_id is not None:
        # After the answer: waiting for the mail server would show that the account exists.
        background_tasks.add_task(
            deliver_workspace_lifecycle_emails, database, email_sender, workspace_id=workspace_id
        )
    return {"data": {"accepted": True}}


@router.post("/password-reset/confirm")
async def confirm_password_reset(
    body: PasswordResetConfirmRequest, database: UserDatabase = Depends(get_user_database)
) -> dict:
    try:
        async with database.transaction() as session:
            await reset_password(session, raw_token=body.token, new_password=body.password)
    except InvalidAccountToken as exc:
        raise HTTPException(status_code=400, detail="Invalid or expired password-reset link") from exc
    return {"data": {"reset": True}}


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    _rate_limit(_login_limiter, _login_ip_limiter, request, body.email)
    async with database.transaction() as session:
        authenticated = await authenticate_account(session, email=body.email, password=body.password)
        if authenticated is None:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        account, workspace = authenticated
        if not account.is_email_verified:
            raise HTTPException(status_code=403, detail="Verify your email before signing in")
        if not await password_unchanged(session, account):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        try:
            raw_session, identity = await issue_session(
                session, account=account, workspace=workspace, ttl_hours=_session_ttl_hours()
            )
        except IntegrityError as exc:  # the account was deleted during this sign-in
            raise HTTPException(status_code=401, detail="Invalid email or password") from exc
    set_browser_session(response, raw_session=raw_session, ttl_hours=_session_ttl_hours(), secure=cookie_secure(request))
    return {"data": {"account_id": identity.account_id, "workspace_id": identity.workspace_id,
                     "email": identity.email, "email_verified": True, "expires_at": identity.expires_at}}


async def _current_identity(request: Request, database: UserDatabase) -> object:
    token = request.cookies.get(USER_SESSION_COOKIE) or ""
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    async with database.transaction() as session:
        identity = await resolve_session(session, raw_token=token)
    if identity is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return identity


@router.get("/me")
async def me(request: Request, database: UserDatabase = Depends(get_user_database)) -> dict:
    identity = await _current_identity(request, database)
    return {"data": {"account_id": identity.account_id, "workspace_id": identity.workspace_id,
                     "email": identity.email, "email_verified": identity.is_email_verified,
                     "expires_at": identity.expires_at}}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    database: UserDatabase = Depends(get_user_database),
    _: None = Depends(require_csrf),
) -> Response:
    identity = await _current_identity(request, database)
    async with database.transaction() as session:
        await revoke_account_sessions(session, account_id=identity.account_id)
    clear_browser_session(response, secure=cookie_secure(request))
    # A returned injected Response keeps the cookies set above; FastAPI does
    # not copy the decorator's status code onto that object automatically.
    response.status_code = status.HTTP_204_NO_CONTENT
    return response
