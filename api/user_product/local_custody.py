"""Provider keys encrypted with AES-256-GCM under a deployment master key.

The ciphertext is bound to its workspace and provider, so a row copied to
another workspace cannot be decrypted there. ``USER_SECRET_KEY`` is base64 of 32
random bytes; losing it makes every stored key unreadable.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_PREFIX = "enc:v1:"


class SecretUnavailable(RuntimeError):
    """A stored provider key cannot be read; the user has to save it again."""


class LocalEncryptedCustody:
    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("USER_SECRET_KEY must be base64 of exactly 32 bytes")
        self._cipher = AESGCM(master_key)

    @staticmethod
    def _context(workspace_id: str, provider: str) -> bytes:
        return f"{workspace_id}:{provider}".encode()

    async def write_provider_secret(self, *, workspace_id: str, provider: str, secret: str) -> str:
        nonce = os.urandom(12)
        sealed = self._cipher.encrypt(nonce, secret.encode(), self._context(workspace_id, provider))
        return _PREFIX + base64.b64encode(nonce + sealed).decode()

    async def read_provider_secret(self, *, workspace_id: str, provider: str, reference: str) -> str:
        if not reference.startswith(_PREFIX):
            raise SecretUnavailable("The stored key was not written by this secret store")
        raw = base64.b64decode(reference[len(_PREFIX):])
        try:
            return self._cipher.decrypt(
                raw[:12], raw[12:], self._context(workspace_id, provider)
            ).decode()
        except InvalidTag as exc:
            raise SecretUnavailable("The stored key cannot be decrypted") from exc


def local_custody_from_env() -> LocalEncryptedCustody | None:
    """Return the encrypted store, None when unset, or raise when malformed."""
    encoded = (os.getenv("USER_SECRET_KEY") or "").strip()
    if not encoded:
        return None
    try:
        key = base64.b64decode(encoded, validate=True)
    except binascii.Error as exc:
        raise ValueError("USER_SECRET_KEY must be base64 of exactly 32 bytes") from exc
    return LocalEncryptedCustody(key)
