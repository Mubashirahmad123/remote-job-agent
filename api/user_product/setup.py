"""Choose the email sender and secret store from deployment settings.

Shared by the API and the worker so both always use the same ones. A missing
setting leaves the feature off; a wrong one says so without printing its value.
"""

from __future__ import annotations

from types import SimpleNamespace

from api.user_product.email import UserProductEmailUnavailable
from api.user_product.local_custody import local_custody_from_env
from api.user_product.oci_email import create_oci_email_sender
from api.user_product.oci_vault import configure_oci_vault_custody
from api.user_product.smtp_email import create_email_sender


def email_sender():
    try:
        sender = create_email_sender()
        if sender is not None:
            return sender
    except UserProductEmailUnavailable as exc:
        print(f"[user-product] email is off: {exc}", flush=True)
        return None
    try:
        return create_oci_email_sender()
    except UserProductEmailUnavailable:
        return None


def secret_custody():
    try:
        custody = local_custody_from_env()
    except ValueError as exc:
        print(f"[user-product] key storage is off: {exc}", flush=True)
        return None
    if custody is not None:
        return custody
    holder = SimpleNamespace(state=SimpleNamespace())
    try:
        configure_oci_vault_custody(holder)
    except (UserProductEmailUnavailable, OSError):
        return None
    return holder.state.user_product_secret_custody
