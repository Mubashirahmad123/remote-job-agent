import asyncio
import argparse

import oci
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from api.user_product.accounts import create_account_workspace
from api.user_product.auth import VERIFY_EMAIL, hash_password
from api.user_product.database import UserDatabase
from api.user_product.email_outbox import (
    LifecycleEmailDeliveryError,
    enqueue_lifecycle_email,
)
from api.user_product.models import Base, LifecycleEmailOutbox
from api.user_product.email import UserProductEmailUnavailable
from api.user_product.oci_email import OCIEmailSender, create_oci_email_sender
from deliver_outbox_worker import _batch_size, _workspace_id, deliver_workspace_batch


class CapturingEmailClient:
    def __init__(self):
        self.calls = []

    def submit_email(self, **kwargs):
        self.calls.append(kwargs)


def test_oci_sender_builds_official_request_and_escapes_action_token():
    client = CapturingEmailClient()
    retry_strategy = object()
    sender = OCIEmailSender(
        client=client,
        sender_address="no-reply@example.test",
        compartment_id="ocid1.compartment.test",
        public_url="https://jobs.example.test/",
        retry_strategy=retry_strategy,
        models=oci.email_data_plane.models,
    )

    asyncio.run(sender.send_verification(email="user@example.test", raw_token="a+b&c"))

    assert len(client.calls) == 1
    call = client.calls[0]
    details = call["submit_email_details"]
    assert isinstance(details, oci.email_data_plane.models.SubmitEmailDetails)
    assert details.sender.compartment_id == "ocid1.compartment.test"
    assert details.sender.sender_address.email == "no-reply@example.test"
    assert details.recipients.to[0].email == "user@example.test"
    assert "https://jobs.example.test/user-verify-email.html?token=a%2Bb%26c" in details.body_text
    assert "token=a%2Bb%26c" in details.body_html
    assert call["retry_strategy"] is retry_strategy


def test_oci_sender_factory_builds_sdk_client_without_network_access():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    sender = create_oci_email_sender(
        environ={
            "OCI_TENANCY_OCID": "ocid1.tenancy.oc1..aaaaaaaabbbbbbbbbbbbbbbb",
            "OCI_USER_OCID": "ocid1.user.oc1..aaaaaaaabbbbbbbbbbbbbbbb",
            "OCI_KEY_FINGERPRINT": "00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00",
            "OCI_REGION": "us-ashburn-1",
            "OCI_COMPARTMENT_OCID": "ocid1.compartment.test",
            "OCI_EMAIL_SENDER": "no-reply@example.test",
            "USER_PRODUCT_PUBLIC_URL": "https://jobs.example.test",
            "OCI_PRIVATE_KEY": private_key_pem,
        }
    )

    assert isinstance(sender, OCIEmailSender)
    assert isinstance(sender.client, oci.email_data_plane.EmailDPClient)
    assert sender.public_url == "https://jobs.example.test"


def test_oci_sender_rejects_non_https_public_url():
    with pytest.raises(UserProductEmailUnavailable, match="HTTPS"):
        create_oci_email_sender(
            environ={
                "OCI_TENANCY_OCID": "ocid1.tenancy.oc1..aaaaaaaabbbbbbbbbbbbbbbb",
                "OCI_USER_OCID": "ocid1.user.oc1..aaaaaaaabbbbbbbbbbbbbbbb",
                "OCI_KEY_FINGERPRINT": "00:00:00:00:00:00:00:00",
                "OCI_REGION": "us-ashburn-1",
                "OCI_COMPARTMENT_OCID": "ocid1.compartment.test",
                "OCI_EMAIL_SENDER": "no-reply@example.test",
                "USER_PRODUCT_PUBLIC_URL": "http://jobs.example.test",
                "OCI_PRIVATE_KEY": "not-used-before-url-validation",
            }
        )


def test_worker_delivers_bounded_workspace_batch_and_disposes_database(tmp_path):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'outbox-worker.db'}")
    client = CapturingEmailClient()
    sender = OCIEmailSender(
        client=client,
        sender_address="no-reply@example.test",
        compartment_id="ocid1.compartment.test",
        public_url="https://jobs.example.test",
        retry_strategy=object(),
        models=oci.email_data_plane.models,
    )

    async def scenario():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with database.transaction() as session:
            account, workspace = await create_account_workspace(
                session,
                email="worker@example.test",
                password_hash=hash_password("safe-password-123"),
            )
            for purpose in (VERIFY_EMAIL, "reset_password"):
                await enqueue_lifecycle_email(
                    session,
                    account_id=account.id,
                    workspace_id=workspace.id,
                    purpose=purpose,
                )
            workspace_id = workspace.id

        delivered = await deliver_workspace_batch(
            database=database,
            sender=sender,
            workspace_id=workspace_id,
            max_messages=1,
        )
        assert delivered == 1
        assert len(client.calls) == 1
        async with database.transaction(workspace_id) as session:
            rows = list(await session.scalars(select(LifecycleEmailOutbox)))
            assert sorted(row.status for row in rows) == ["pending", "sent"]
        return workspace_id

    workspace_id = asyncio.run(scenario())
    asyncio.run(database.dispose())
    assert _workspace_id(workspace_id) == workspace_id


def test_worker_exits_as_failed_when_email_delivery_needs_retry(tmp_path):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'outbox-failure.db'}")

    class FailingSender:
        async def send_verification(self, *, email: str, raw_token: str) -> None:
            raise RuntimeError("transport failure")

        async def send_password_reset(self, *, email: str, raw_token: str) -> None:
            raise AssertionError("unexpected password-reset email")

    async def scenario():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with database.transaction() as session:
            account, workspace = await create_account_workspace(
                session,
                email="retry@example.test",
                password_hash=hash_password("safe-password-123"),
            )
            await enqueue_lifecycle_email(
                session,
                account_id=account.id,
                workspace_id=workspace.id,
                purpose=VERIFY_EMAIL,
            )
            workspace_id = workspace.id

        with pytest.raises(LifecycleEmailDeliveryError):
            await deliver_workspace_batch(
                database=database,
                sender=FailingSender(),
                workspace_id=workspace_id,
                max_messages=1,
            )
        async with database.transaction(workspace_id) as session:
            item = await session.scalar(select(LifecycleEmailOutbox))
            assert item is not None
            assert item.status == "pending"
            assert item.attempts == 1
            assert item.last_error_code == "RuntimeError"

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(database.dispose())


@pytest.mark.parametrize("value", ["0", "101", "not-a-number"])
def test_worker_rejects_out_of_range_batch_sizes(value):
    with pytest.raises(argparse.ArgumentTypeError):
        _batch_size(value)


def test_worker_requires_workspace_uuid():
    with pytest.raises(argparse.ArgumentTypeError):
        _workspace_id("not-a-workspace")
