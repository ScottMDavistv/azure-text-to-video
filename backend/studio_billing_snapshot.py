"""Versioned, scoped billing snapshots. No provider credentials or calls."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import re
from uuid import UUID

from azure.identity import ManagedIdentityCredential
from azure.storage.blob import ContainerClient

KINDS = {"fal": "fal-credit", "azure": "azure-month-to-date"}
MAX_BYTES = 4096
MAX_CENTS = 10**12
SCOPE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z", re.ASCII)
ACCOUNT = re.compile(r"[a-z0-9]{3,24}\Z", re.ASCII)
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z\Z")
CURRENCY = re.compile(r"[A-Z]{3}\Z", re.ASCII)
ENVIRONMENTS = {"dev": "Dev", "production": "Production"}
FRESH_LIMIT = {"fal": timedelta(hours=24), "azure": timedelta(hours=48)}


def uuid_text(value):
    try:
        return value if str(UUID(value)) == value and UUID(value).int else None
    except (TypeError, ValueError, AttributeError):
        return None


def checked_environment(value):
    if value not in ENVIRONMENTS:
        raise ValueError("billing environment invalid")
    return value


def checked_scope(source, value):
    if not isinstance(value, str) or not (uuid_text(value) if source == "azure" else SCOPE_NAME.fullmatch(value)):
        raise ValueError("billing scope invalid")
    return value


def utc_now():
    return datetime.now(timezone.utc)


def as_stamp(now):
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def month_start(now):
    return now.date().replace(day=1).isoformat()


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def reject_constant(_text):
    raise ValueError("invalid JSON number")


def snapshot(source, environment, scope, now, cents, currency=None):
    if cents is None:
        return None
    doc = {"kind": KINDS[source], "environment": environment, "scope_id": scope, "currency": currency,
           "amount_cents": cents, "checked_at": as_stamp(now)}
    if source == "azure":
        doc.update(period_start=month_start(now), basis="actual_cost")
    return doc


def encode(source, environment, scope, now, value):
    return json.dumps({"schema": 1, "source": source, "environment": environment,
                       "scope_id": scope, "checked_at": as_stamp(now), "snapshot": value},
                      separators=(",", ":"), allow_nan=False).encode()


def decode(raw, source, environment, scope, now):
    if len(raw) > MAX_BYTES:
        raise ValueError("billing snapshot too large")
    record = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    expected = {"schema", "source", "environment", "scope_id", "checked_at", "snapshot"}
    if (type(record) is not dict or set(record) != expected or type(record["schema"]) is not int
            or record["schema"] != 1 or (record["source"], record["environment"], record["scope_id"])
            != (source, environment, scope)):
        raise ValueError("billing snapshot scope mismatch")
    stamp = record["checked_at"]
    if not isinstance(stamp, str) or not STAMP.fullmatch(stamp):
        raise ValueError("billing snapshot timestamp invalid")
    checked = datetime.fromisoformat(stamp)
    if checked > now or now - checked > FRESH_LIMIT[source] or (
            source == "azure" and month_start(checked) != month_start(now)):
        return None
    value = record["snapshot"]
    if value is None:
        return None
    if type(value) is not dict:
        raise ValueError("billing value invalid")
    cents, currency = value.get("amount_cents"), value.get("currency")
    if (type(cents) is not int or abs(cents) > MAX_CENTS or (source == "fal" and cents < 0)
            or not isinstance(currency, str) or not CURRENCY.fullmatch(currency)):
        raise ValueError("billing money invalid")
    expected_value = snapshot(source, environment, scope, checked, cents, currency)
    if value != expected_value:
        raise ValueError("billing value mismatch")
    return expected_value


def checked_account(value):
    if not isinstance(value, str) or not ACCOUNT.fullmatch(value):
        raise ValueError("billing snapshot account invalid")
    return value


def checked_identity(value):
    if not uuid_text(value):
        raise ValueError("billing identity invalid")
    return value


@contextmanager
def open_billing_container(account, environment, client_id):
    account, environment = checked_account(account), checked_environment(environment)
    with ManagedIdentityCredential(client_id=checked_identity(client_id)) as credential:
        # A different deployment account per environment is required. Neither
        # the caller nor the provider can select a URL, container, or blob name.
        with ContainerClient(account_url=f"https://{account}.blob.core.windows.net",
                        container_name=f"studio-billing-{environment}",
                        credential=credential, max_single_get_size=MAX_BYTES + 1,
                        retry_total=0, retry_connect=0, retry_read=0, retry_status=0,
                        connection_timeout=4, read_timeout=4, logging_enable=False) as client:
            yield client


def read_snapshot(client):
    return client.download_blob(offset=0, length=MAX_BYTES + 1, max_concurrency=1,
                                timeout=5, logging_enable=False).readall()
