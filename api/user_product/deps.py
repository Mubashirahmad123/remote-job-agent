"""FastAPI dependencies for the isolated user product.

The database is deliberately lazy: adding these routes must not make the
personal-agent dashboard require PostgreSQL before the user product is deployed.
Tests inject an explicit database on ``app.state``; production creates one only
after ``USER_DATABASE_URL`` passes the PostgreSQL-only configuration check.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from api.user_product.auth import SessionIdentity, resolve_session
from api.user_product.database import UserDatabase, UserProductConfigurationError
from api.user_product.security import USER_SESSION_COOKIE


def get_user_database(request: Request) -> UserDatabase:
    injected = getattr(request.app.state, "user_product_database", None)
    if injected is not None:
        return injected
    try:
        database = UserDatabase()
    except UserProductConfigurationError as exc:
        raise HTTPException(status_code=503, detail="User product is not configured") from exc
    request.app.state.user_product_database = database
    return database


async def require_user_identity(
    request: Request, database: UserDatabase = Depends(get_user_database)
) -> SessionIdentity:
    """Resolve the user-product cookie; legacy operator credentials never pass."""
    raw_session = request.cookies.get(USER_SESSION_COOKIE) or ""
    async with database.transaction() as session:
        identity = await resolve_session(session, raw_token=raw_session)
    if identity is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return identity
