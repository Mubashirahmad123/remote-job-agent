"""Lifecycle email over any SMTP account, plus a print-only local mode."""

from __future__ import annotations

import asyncio
import os
import smtplib
import ssl
from collections.abc import Mapping
from email import policy
from email.message import EmailMessage
from urllib.parse import quote, urlsplit

from api.user_product.email import UserProductEmailUnavailable

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class _LinkSender:
    def __init__(self, public_url: str) -> None:
        self.public_url = public_url.rstrip("/")

    async def send_verification(self, *, email: str, raw_token: str) -> None:
        await self._deliver(
            email, "Verify your email address", "/user-verify-email.html", raw_token, "24 hours"
        )

    async def send_password_reset(self, *, email: str, raw_token: str) -> None:
        await self._deliver(
            email, "Reset your password", "/user-password-reset.html", raw_token, "1 hour"
        )

    async def send_message(
        self, *, email: str, subject: str, text: str, html: str, headers: dict[str, str]
    ) -> None:
        await self._send(email, subject, text, html, headers)

    async def _deliver(self, email: str, subject: str, path: str, raw_token: str, expiry: str) -> None:
        link = f"{self.public_url}{path}?token={quote(raw_token, safe='')}"
        await self._send(email, subject, f"{subject}: {link}\n\nThis link expires in {expiry}.\n")

    async def _send(self, email: str, subject: str, body: str, html: str | None = None,
                    headers: Mapping[str, str] | None = None) -> None:
        raise NotImplementedError


class LocalLinkSender(_LinkSender):
    """Development only: print the link in the server's own terminal."""

    async def _send(self, email: str, subject: str, body: str, html: str | None = None,
                    headers: Mapping[str, str] | None = None) -> None:
        print(f"[local mode] email for {email}: {subject}\n{body}", flush=True)


class SMTPEmailSender(_LinkSender):
    def __init__(self, *, host: str, port: int, username: str, password: str,
                 sender: str, public_url: str) -> None:
        super().__init__(public_url)
        self.host, self.port = host, port
        self.username, self.password, self.sender = username, password, sender

    async def _send(self, email: str, subject: str, body: str, html: str | None = None,
                    headers: Mapping[str, str] | None = None) -> None:
        # The default 78-character limit would encode, and so break, a long link in a header.
        message = EmailMessage(policy.SMTP.clone(max_line_length=998))
        message["From"], message["To"], message["Subject"] = self.sender, email, subject
        for name, value in (headers or {}).items():
            message[name] = value
        message.set_content(body)
        if html is not None:
            message.add_alternative(html, subtype="html")
        try:
            await asyncio.to_thread(self._transmit, message)
        except (OSError, smtplib.SMTPException) as exc:
            raise UserProductEmailUnavailable("SMTP delivery failed") from exc

    def _transmit(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        if self.port == 465:
            client = smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=context)
        else:
            client = smtplib.SMTP(self.host, self.port, timeout=20)
        with client:
            if self.port != 465:
                client.starttls(context=context)
            if self.username:
                client.login(self.username, self.password)
            client.send_message(message)


def create_email_sender(environ: Mapping[str, str] | None = None) -> _LinkSender | None:
    """Return the configured sender, or None when neither mode is set up."""
    env = os.environ if environ is None else environ
    public_url = env.get("USER_PRODUCT_PUBLIC_URL", "").strip()
    parsed = urlsplit(public_url)
    is_local = parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS

    if env.get("USER_PRODUCT_LOCAL_MODE", "").strip().lower() == "true":
        # Printing sign-in links is only safe where the terminal is the user's.
        if not is_local:
            raise UserProductEmailUnavailable(
                "USER_PRODUCT_LOCAL_MODE needs USER_PRODUCT_PUBLIC_URL=http://localhost:<port>"
            )
        return LocalLinkSender(public_url)

    host = env.get("USER_SMTP_HOST", "").strip()
    if not host:
        return None
    sender = env.get("USER_SMTP_FROM", "").strip()
    if not sender or not parsed.hostname or not (is_local or parsed.scheme == "https"):
        raise UserProductEmailUnavailable(
            "SMTP needs USER_SMTP_FROM and an https USER_PRODUCT_PUBLIC_URL"
        )
    try:
        port = int(env.get("USER_SMTP_PORT", "").strip() or 587)
    except ValueError as exc:
        raise UserProductEmailUnavailable("USER_SMTP_PORT must be a number") from exc
    return SMTPEmailSender(
        host=host, port=port, username=env.get("USER_SMTP_USERNAME", "").strip(),
        password=env.get("USER_SMTP_PASSWORD", ""), sender=sender, public_url=public_url,
    )
