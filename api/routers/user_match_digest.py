"""The "stop these emails" link. It needs no login: its token is the permission."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from api.user_product.auth import InvalidAccountToken
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database
from api.user_product.match_digest import stop_match_digest

router = APIRouter(prefix="/api/user/v1/match-digest", tags=["user-match-digest"])


@router.post("/stop")
async def stop(
    token: str = Query(min_length=1, max_length=200),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """POST only, because mail scanners open every link with GET.

    The token is in the URL so that a mail provider's one-click unsubscribe,
    which posts a fixed body, works too. No cookie is read, so no CSRF check.
    """
    try:
        async with database.transaction() as session:
            await stop_match_digest(session, raw_token=token)
    except InvalidAccountToken as exc:
        raise HTTPException(status_code=400, detail="This link is not valid or has expired.") from exc
    return {"data": {"stopped": True}}
