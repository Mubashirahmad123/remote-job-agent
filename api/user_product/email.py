"""Email-delivery boundary.  Raw lifecycle tokens never enter the database."""

from __future__ import annotations

from typing import Protocol

from fastapi import HTTPException, Request


class LifecycleEmailSender(Protocol):
    public_url: str

    async def send_verification(self, *, email: str, raw_token: str) -> None: ...

    async def send_password_reset(self, *, email: str, raw_token: str) -> None: ...

    async def send_message(
        self, *, email: str, subject: str, text: str, html: str, headers: dict[str, str]
    ) -> None: ...


class UserProductEmailUnavailable(RuntimeError):
    """Raised until the OCI Email Delivery adapter is configured."""


def get_lifecycle_email_sender(request: Request) -> LifecycleEmailSender:
    sender = getattr(request.app.state, "user_product_email_sender", None)
    if sender is None:
        raise HTTPException(status_code=503, detail="User email delivery is not configured")
    return sender
