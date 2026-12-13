"""The only billing fields the gateway can expose. Never a provider proxy."""
import re

from studio_owner_gateway.config import canonical_uuid

NIL_ID = "00000000-0000-0000-0000-000000000000"
ACCOUNT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z", re.ASCII)
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z\Z")
KINDS = {"fal": "fal-credit", "azure": "azure-month-to-date"}


def settings(env):
    environment = env.get("STUDIO_BILLING_ENV")
    account = env.get("STUDIO_BILLING_FAL_ACCOUNT", "")
    subscription = canonical_uuid(env.get("STUDIO_BILLING_AZURE_SUBSCRIPTION"))
    if (env.get("STUDIO_ENABLE_BILLING_READS") != "true" or environment not in {"dev", "production"}
            or not ACCOUNT.fullmatch(account) or not subscription or subscription == NIL_ID):
        return None
    return environment, {"fal": account, "azure": subscription}


def sanitize(document, project, config):
    environment, scopes = config
    if (type(document) is not dict or set(document) != {"project_id", "environment", "fal", "azure"}
            or document["project_id"] != project or document["environment"] != environment):
        raise ValueError("billing response scope mismatch")
    result = {"project_id": project, "environment": environment, "fal": None, "azure": None}
    for source, kind in KINDS.items():
        item = document[source]
        if item is None:
            continue
        label = ("Dev" if environment == "dev" else "Production") + (
            " subscription" if source == "azure" else " Fal account")
        binding = {"kind": kind, "scopeLabel": label, "environment": environment, "scopeId": scopes[source]}
        if type(item) is not dict or set(item) != {"binding", "snapshot"} or item["binding"] != binding:
            continue
        value = item["snapshot"]
        expected = {"kind", "scope_id", "environment", "amount_cents", "currency", "checked_at"}
        if source == "azure":
            expected |= {"basis", "period_start"}
        if (type(value) is not dict or set(value) != expected
                or (value["kind"], value["scope_id"], value["environment"], value["currency"])
                != (kind, scopes[source], environment, "USD")
                or type(value["amount_cents"]) is not int or abs(value["amount_cents"]) > 10**12
                or (source == "fal" and value["amount_cents"] < 0)
                or type(value["checked_at"]) is not str or not STAMP.fullmatch(value["checked_at"])):
            continue
        if source == "azure" and (value["basis"] != "actual_cost"
                                  or value["period_start"] != value["checked_at"][:7] + "-01"):
            continue
        result[source] = {"binding": binding, "snapshot": value}
    return result
