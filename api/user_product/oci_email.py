"""OCI Email Delivery adapter for user-product lifecycle messages."""

from __future__ import annotations

import asyncio
import html
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import FastAPI

from api.user_product.email import LifecycleEmailSender, UserProductEmailUnavailable


class OCIEmailSender(LifecycleEmailSender):
    """Send lifecycle messages with the official OCI SDK and request signer."""

    def __init__(
        self,
        *,
        client: Any,
        sender_address: str,
        compartment_id: str,
        public_url: str,
        retry_strategy: Any,
        models: Any,
    ) -> None:
        self.client = client
        self.sender_address = sender_address
        self.compartment_id = compartment_id
        self.public_url = public_url.rstrip("/")
        self.retry_strategy = retry_strategy
        self.models = models

    async def send_verification(self, *, email: str, raw_token: str) -> None:
        link = self._action_url("/user-verify-email.html", raw_token)
        await self._send(
            email=email,
            subject="Verify your email address",
            action="Verify email",
            link=link,
            expiry="24 hours",
        )

    async def send_password_reset(self, *, email: str, raw_token: str) -> None:
        link = self._action_url("/user-password-reset.html", raw_token)
        await self._send(
            email=email,
            subject="Reset your password",
            action="Reset password",
            link=link,
            expiry="1 hour",
        )

    def _action_url(self, path: str, raw_token: str) -> str:
        return f"{self.public_url}{path}?token={quote(raw_token, safe='')}"

    async def _send(
        self,
        *,
        email: str,
        subject: str,
        action: str,
        link: str,
        expiry: str,
    ) -> None:
        safe_link = html.escape(link, quote=True)
        body_text = f"{action}: {link}\nThis link expires in {expiry}."
        body_html = (
            f"<p>Use the link below to {action.lower()}.</p>"
            f'<p><a href="{safe_link}">{html.escape(action)}</a></p>'
            f"<p>This link expires in {html.escape(expiry)}.</p>"
        )
        await self.send_message(email=email, subject=subject, text=body_text, html=body_html, headers={})

    async def send_message(
        self, *, email: str, subject: str, text: str, html: str, headers: dict[str, str]
    ) -> None:
        details = self.models.SubmitEmailDetails(
            sender=self.models.Sender(
                sender_address=self.models.EmailAddress(email=self.sender_address),
                compartment_id=self.compartment_id,
            ),
            recipients=self.models.Recipients(
                to=[self.models.EmailAddress(email=email)]
            ),
            subject=subject,
            body_text=text,
            body_html=html,
            reply_to=[self.models.EmailAddress(email=self.sender_address)],
            header_fields=headers or None,
        )
        try:
            await asyncio.to_thread(
                self.client.submit_email,
                submit_email_details=details,
                retry_strategy=self.retry_strategy,
            )
        except Exception as exc:
            raise UserProductEmailUnavailable(
                "OCI Email Delivery request failed"
            ) from exc


def create_oci_email_sender(
    *, environ: Mapping[str, str] | None = None
) -> OCIEmailSender:
    """Build the sender from deployment-injected OCI credentials."""
    env = os.environ if environ is None else environ
    required = (
        "OCI_TENANCY_OCID",
        "OCI_USER_OCID",
        "OCI_KEY_FINGERPRINT",
        "OCI_REGION",
        "OCI_COMPARTMENT_OCID",
        "OCI_EMAIL_SENDER",
        "USER_PRODUCT_PUBLIC_URL",
    )
    missing = [name for name in required if not env.get(name, "").strip()]
    private_key = env.get("OCI_PRIVATE_KEY", "")
    private_key_path = env.get("OCI_PRIVATE_KEY_PATH", "")
    if not private_key and not private_key_path:
        missing.append("OCI_PRIVATE_KEY or OCI_PRIVATE_KEY_PATH")
    if missing:
        raise UserProductEmailUnavailable(
            "Missing OCI email configuration: " + ", ".join(missing)
        )

    public_url = env["USER_PRODUCT_PUBLIC_URL"].strip()
    parsed_url = urlsplit(public_url)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.netloc
        or parsed_url.username
        or parsed_url.password
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise UserProductEmailUnavailable(
            "USER_PRODUCT_PUBLIC_URL must be an HTTPS base URL"
        )

    try:
        import oci
    except ImportError as exc:
        raise UserProductEmailUnavailable(
            "OCI SDK is unavailable; install the bounded oci dependency"
        ) from exc

    try:
        config = {
            "tenancy": env["OCI_TENANCY_OCID"],
            "user": env["OCI_USER_OCID"],
            "fingerprint": env["OCI_KEY_FINGERPRINT"],
            "key_file": private_key_path or None,
            "key_content": private_key or None,
            "region": env["OCI_REGION"],
        }
        client = oci.email_data_plane.EmailDPClient(
            config,
            timeout=(10, 20),
        )
    except Exception as exc:
        raise UserProductEmailUnavailable(
            "OCI Email Delivery configuration could not be initialized"
        ) from exc

    return OCIEmailSender(
        client=client,
        sender_address=env["OCI_EMAIL_SENDER"].strip(),
        compartment_id=env["OCI_COMPARTMENT_OCID"].strip(),
        public_url=public_url,
        retry_strategy=oci.retry.NoneRetryStrategy(),
        models=oci.email_data_plane.models,
    )


def configure_oci_email_sender(app: FastAPI) -> OCIEmailSender:
    """Configure email delivery on the FastAPI application when credentials exist."""
    sender = create_oci_email_sender()
    app.state.user_product_email_sender = sender
    return sender
