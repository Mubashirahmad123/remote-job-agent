"""OCI Vault boundary. No implementation may return a user-provided secret."""

from __future__ import annotations

from typing import Protocol

from fastapi import HTTPException, Request


class SecretCustody(Protocol):
    async def write_provider_secret(self, *, workspace_id: str, provider: str, secret: str) -> str: ...


def get_secret_custody(request: Request) -> SecretCustody:
    custody = getattr(request.app.state, "user_product_secret_custody", None)
    if custody is None:
        raise HTTPException(status_code=503, detail="User secret storage is not configured")
    return custody
