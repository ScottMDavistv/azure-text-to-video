"""Native-only bearer factory for a separately attested capture source.

The launcher must obtain actual source and identity binding through trusted
named-execution readback. This module is deliberately not a launcher or an
authority for values entered by an operator.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from uuid import UUID

from v43_private_wire import NativeBearer
from v43_restore_gate import RestoreHeld


@dataclass(frozen=True, slots=True)
class Binding:
    source_id: str
    execution_id: str
    client_id: str
    principal_id: str
    identity_resource_id: str


_SCOPE = {
    "https://vault.azure.net": "https://vault.azure.net/.default",
    "https://storage.azure.com": "https://storage.azure.com/.default",
    "https://management.azure.com": "https://management.azure.com/.default",
}


def _guid(value):
    try:
        return type(value) is str and value == str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        return False


def native_bearer_factory(
    approved: Binding, *, verified_readback, expected_deadline,
    clock=lambda: datetime.now(timezone.utc), credential_factory=None,
):
    """Bind one verified execution to one explicitly selected managed identity.

    verified_readback is a reviewed source-attestation adapter. No operator
    input, token parsing, Azure CLI, default credential chain or fallback.
    Construction of ManagedIdentityCredential is lazy and occurs only after
    the execution and deadline are verified.
    """
    if (not isinstance(expected_deadline, datetime) or expected_deadline.utcoffset() != timedelta(0) or
            not isinstance(approved, Binding) or not _guid(approved.client_id) or
            not _guid(approved.principal_id) or not all(type(x) is str and 1 <= len(x) <= 512
            for x in (approved.source_id, approved.execution_id, approved.identity_resource_id)) or
            not re.fullmatch(
                r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[a-z0-9_.()-]+/"
                r"providers/microsoft\.managedidentity/userassignedidentities/[a-z0-9_-]+",
                approved.identity_resource_id.lower(), re.ASCII)):
        raise RestoreHeld("invalid named execution or identity pin")

    def guard():
        now = clock()
        if (not isinstance(now, datetime) or now.utcoffset() != timedelta(0) or
                now >= expected_deadline):
            raise RestoreHeld("native credential deadline reached")
        return now

    credential = None

    def bearer(audience, deadline):
        nonlocal credential
        if audience not in _SCOPE or deadline != expected_deadline:
            raise RestoreHeld("credential audience or deadline not approved")
        guard()
        try:
            actual = verified_readback()
        except Exception:
            raise RestoreHeld("native execution readback unavailable") from None
        if not isinstance(actual, Binding) or actual != approved:
            raise RestoreHeld("native execution or managed identity differs from the pin")
        guard()
        try:
            if credential is None:
                if credential_factory is None:
                    from azure.identity import ManagedIdentityCredential
                    factory = ManagedIdentityCredential
                else:
                    factory = credential_factory
                credential = factory(client_id=approved.client_id, retry_total=0,
                                     connection_timeout=5, read_timeout=5)
            result = credential.get_token(_SCOPE[audience])
        except Exception:
            raise RestoreHeld("managed identity did not return a credential") from None
        now = guard()
        if (type(getattr(result, "expires_on", None)) is not int or result.expires_on <= now.timestamp() or
                type(getattr(result, "token", None)) is not str or not result.token):
            raise RestoreHeld("native credential is missing or expired")
        return NativeBearer(actual.principal_id, actual.source_id, result.token)

    return bearer
