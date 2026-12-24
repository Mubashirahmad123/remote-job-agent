"""Write-only provider settings for a user workspace."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.integrations import WorkspaceIntegrationRepository
from api.user_product.schemas import ProviderSecretRequest
from api.user_product.secrets import SecretCustody, get_secret_custody
from api.user_product.security import clear_browser_session, cookie_secure, require_csrf
from api.user_product.sessions import WorkspaceSessionRepository

router = APIRouter(
    prefix="/api/user/v1/settings", tags=["user-settings"], dependencies=[Depends(require_user_identity)]
)
_SUPPORTED_PROVIDERS = frozenset({"gemini", "groq", "mistral", "glm", "ollama"})


def _public(record) -> dict:
    return {"provider": record.provider, "configured": True, "validated_at": record.validated_at,
            "updated_at": record.updated_at}


def _public_session(record, current_session_id: str) -> dict:
    return {
        "id": record.id,
        "created_at": record.created_at,
        "last_seen_at": record.last_seen_at,
        "expires_at": record.expires_at,
        "is_current": record.id == current_session_id,
    }


@router.get("/sessions")
async def list_sessions(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        records = await WorkspaceSessionRepository(
            session, account_id=identity.account_id, workspace_id=identity.workspace_id
        ).list()
    return {"data": [_public_session(record, identity.session_id) for record in records]}


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: str,
    request: Request,
    response: Response,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> Response:
    async with database.transaction(identity.workspace_id) as session:
        removed = await WorkspaceSessionRepository(
            session, account_id=identity.account_id, workspace_id=identity.workspace_id
        ).revoke(session_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Session not found")
    if session_id == identity.session_id:
        clear_browser_session(response, secure=cookie_secure(request))
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/integrations")
async def list_integrations(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        records = await WorkspaceIntegrationRepository(session, identity.workspace_id).list()
    return {"data": [_public(record) for record in records]}


@router.put("/integrations/{provider}")
async def replace_provider_secret(
    provider: str,
    body: ProviderSecretRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
    custody: SecretCustody = Depends(get_secret_custody),
) -> dict:
    provider = provider.strip().lower()
    if provider not in _SUPPORTED_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unsupported provider")
    # The raw value crosses this one boundary to OCI Vault (or an injected
    # equivalent). It is never added to a model, response, log, or database row.
    reference = await custody.write_provider_secret(
        workspace_id=identity.workspace_id, provider=provider, secret=body.secret
    )
    if not reference:
        raise HTTPException(status_code=502, detail="Provider secret storage did not confirm a reference")
    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceIntegrationRepository(session, identity.workspace_id).upsert(
            provider=provider, vault_secret_ref=reference
        )
    return {"data": _public(record)}
