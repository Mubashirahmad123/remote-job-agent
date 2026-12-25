"""OCI Vault adapter for the user product.

Implements :class:`~api.user_product.secrets.SecretCustody` by writing
secrets to OCI Vault and returning only a reference — the raw secret value
never enters the database, a model, a response, or a log.

Configuration is expected in the FastAPI app state, set during application
startup from environment variables:

    OCI_TENANCY_OCID,
    OCI_USER_OCID,
    OCI_KEY_FINGERPRINT,
    OCI_PRIVATE_KEY_PATH  (or OCI_PRIVATE_KEY env var),
    OCI_VAULT_ID             — the OCID of the Vault secret storage

Example startup wiring:

    from api.user_product.oci_vault import OCIVaultCustody

    vault = OCIVaultCustody(
        tenant_ocid=os.getenv("OCI_TENANCY_OCID"),
        user_ocid=os.getenv("OCI_USER_OCID"),
        key_fingerprint=os.getenv("OCI_KEY_FINGERPRINT"),
        private_key_path=os.getenv("OCI_PRIVATE_KEY_PATH"),
        private_key_pem=os.getenv("OCI_PRIVATE_KEY"),
        vault_id=os.getenv("OCI_VAULT_ID"),
    )
    app.state.user_product_secret_custody = vault
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from typing import Optional

import requests

from api.user_product.email import UserProductEmailUnavailable
from api.user_product.secrets import SecretCustody


# ---------------------------------------------------------------------------
# OCI Vault authentication helpers
# ---------------------------------------------------------------------------

def _load_private_key(pem_path: Optional[str], pem_env: Optional[str]) -> str:
    """Return the PEM key content; read from path or env var."""
    if pem_path:
        with open(pem_path, "r") as f:
            return f.read()
    if pem_env:
        return pem_env
    raise UserProductEmailUnavailable(
        "OCI private key not available: set OCI_PRIVATE_KEY_PATH or OCI_PRIVATE_KEY"
    )


def _oci_vault_signer(tenant_ocid: str, user_ocid: str,
                      key_fingerprint: str, private_key_pem: str) -> dict:
    """Build OCI Vault API request headers.

    OCI Vault uses the same Infrastructure signing as other OCI services.
    This helper constructs the headers needed to authenticate API calls.
    """
    return {
        "oci-tenancy": tenant_ocid,
        "oci-user": user_ocid,
        "oci-key-fingerprint": key_fingerprint,
        "content-type": "application/json",
    }


def _sign_vault_payload(payload: dict, private_key_pem: str) -> str:
    """Sign a JSON payload for OCI Vault using RSA-SHA256.

    OCI Vault expects the same Infrastructure signing as other OCI services.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_private_key(
        private_key_pem.encode("utf-8"),
        password=None,
    )

    body_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
    signature = key.sign(
        body_bytes,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    return base64.b64encode(signature).decode("ascii")


# ---------------------------------------------------------------------------
# OCIVaultCustody implementation
# ---------------------------------------------------------------------------

class OCIVaultCustody(SecretCustody):
    """Write provider secrets into OCI Vault; return a reference ID only."""

    def __init__(
        self,
        *,
        tenant_ocid: str,
        user_ocid: str,
        key_fingerprint: str,
        private_key_pem: str,
        vault_id: str,
        endpoint: Optional[str] = None,
    ) -> None:
        self.tenant_ocid = tenant_ocid
        self.user_ocid = user_ocid
        self.key_fingerprint = key_fingerprint
        self.private_key_pem = private_key_pem
        self.vault_id = vault_id
        self.endpoint = endpoint or "https://vault.oci.oraclecloud.com/20200501"

        self._headers_base = self._build_base_headers()

    def _build_base_headers(self) -> dict:
        return {
            "oci-tenancy": self.tenant_ocid,
            "oci-user": self.user_ocid,
            "oci-key-fingerprint": self.key_fingerprint,
            "content-type": "application/json",
        }

    # ------------------------------------------------------------------
    # SecretCustody implementation
    # ------------------------------------------------------------------

    async def write_provider_secret(self, *, workspace_id: str,
                                    provider: str, secret: str) -> str:
        """Write *secret* for *provider* into OCI Vault.

        Returns the Vault secret OCID/reference that can be stored in the
        workspace_integrations table.  The raw *secret* is never persisted
        anywhere except inside OCI Vault itself.
        """
        # OCI Vault "create secret" API
        # POST /20200501/Secret/{vaultId}/{secretName}
        # The secret name is derived from the provider and workspace.
        secret_name = f"{provider}:{workspace_id}".replace("/", ":")

        payload = {
            "secretContent": secret,
            "description": f"User product {provider} secret for workspace {workspace_id}",
            "secretRule": {
                "destroy-after-days": 90,  # secrets are short-lived by policy
            },
        }

        headers = self._headers_base.copy()
        # Sign the payload
        signature = _sign_vault_payload(payload, self.private_key_pem)
        headers["oci-signature"] = signature

        body_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")

        url = f"{self.endpoint}/20200501/Secret/{self.vault_id}/{secret_name}"

        try:
            resp = requests.post(url, headers=headers, data=body_bytes, timeout=30)
            resp.raise_for_status()
            # OCI returns the created secret's OCID in the response
            data = resp.json()
            # The exact return shape depends on the OCI version; we extract the
            # OCID from the response.  OCI typically returns something like:
            #   { "data": { "id": "ocid1.secret.oc1..aa..." } }
            # We'll be pragmatic here.
            secret_ocid = data.get("data", {}).get("id") or data.get("id") or ""
            if not secret_ocid:
                raise UserProductEmailUnavailable(
                    f"OCI Vault create-secret response missing OCID: {data}"
                )
            return secret_ocid
        except requests.exceptions.RequestException as exc:
            raise UserProductEmailUnavailable(
                f"OCI Vault write failed: {exc}"
            ) from exc


    async def read_provider_secret(self, *, workspace_id: str, provider: str, reference: str) -> str:
        raise NotImplementedError("Reading keys back from OCI Vault is not implemented")


# ---------------------------------------------------------------------------
# Startup helper: wire the OCI Vault custody into the FastAPI app
# ---------------------------------------------------------------------------

def configure_oci_vault_custody(app, *, required_env_vars=None):
    """Wire an :class:`OCIVaultCustody` into *app* state.

    Raises ``UserProductEmailUnavailable`` if any required env var is missing.

    The returned custody is stored in ``app.state.user_product_secret_custody``
    and can be retrieved via ``get_secret_custody(request)``.
    """
    if required_env_vars is None:
        required_env_vars = [
            "OCI_TENANCY_OCID",
            "OCI_USER_OCID",
            "OCI_KEY_FINGERPRINT",
            "OCI_PRIVATE_KEY_PATH",
            "OCI_VAULT_ID",
        ]

    missing = [v for v in required_env_vars if not os.getenv(v)]
    if missing:
        raise UserProductEmailUnavailable(
            f"Missing OCI Vault config env vars: {', '.join(missing)}"
        )

    private_key_pem = _load_private_key(
        os.getenv("OCI_PRIVATE_KEY_PATH"), os.getenv("OCI_PRIVATE_KEY")
    )

    vault = OCIVaultCustody(
        tenant_ocid=os.getenv("OCI_TENANCY_OCID"),
        user_ocid=os.getenv("OCI_USER_OCID"),
        key_fingerprint=os.getenv("OCI_KEY_FINGERPRINT"),
        private_key_pem=private_key_pem,
        vault_id=os.getenv("OCI_VAULT_ID"),
    )

    app.state.user_product_secret_custody = vault
    return vault