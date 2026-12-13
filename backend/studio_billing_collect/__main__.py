"""Read-only provider collector. Runs separately from API, Studio and workers."""
from contextlib import ExitStack
from decimal import Decimal, ROUND_HALF_UP
import http.client
import json
import os
import re
import sys

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.identity import ManagedIdentityCredential

from studio_billing_snapshot import (
    CURRENCY, MAX_CENTS, checked_account, checked_environment, checked_identity, checked_scope,
    as_stamp, encode, open_billing_container, reject_constant, snapshot, unique_pairs, utc_now, uuid_text,
)

FAL_HOST = "api.fal.ai"
FAL_PATH = "/v1/account/billing?expand=credits"
ARM_HOST = "management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"
ARM_VERSION = "2025-03-01"
AZURE_QUERY = {"type": "ActualCost", "timeframe": "MonthToDate", "dataset": {
    "granularity": "None", "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"}},
}}
_BODY_MAX = 64 * 1024
_SECRET = re.compile(r"[A-Za-z0-9._~:/+-]{1,512}\Z", re.ASCII)


class Unavailable(ValueError):
    """Definite no data or invalid/unverified billing data."""


class TryLater(ValueError):
    """Transport/server limit; the prior observation remains timestamped."""


def request_json(method, host, path, authorization, *, body=None):
    conn = http.client.HTTPSConnection(host, timeout=7)
    try:
        conn.request(method, path, body=None if body is None else json.dumps(body).encode(),
                     headers={"Authorization": authorization, "Accept": "application/json",
                              "Accept-Encoding": "identity",
                              **({"Content-Type": "application/json"} if body is not None else {})})
        with conn.getresponse() as response:
            code = response.status
            if code == 429 or code >= 500:
                raise TryLater("billing service temporarily unavailable")
            if code != 200:
                raise Unavailable("billing service did not return data")
            if ((response.getheader("content-type") or "").split(";")[0].strip().lower() != "application/json"
                    or response.getheader("content-encoding") not in {None, "identity"}):
                raise Unavailable("billing media type unsupported")
            raw = response.read(_BODY_MAX + 1)
            if len(raw) > _BODY_MAX:
                raise Unavailable("billing response too large")
        try:
            doc = json.loads(raw, parse_float=Decimal, object_pairs_hook=unique_pairs,
                             parse_constant=reject_constant)
        except (ValueError, ArithmeticError, RecursionError) as error:
            raise Unavailable("billing response invalid") from error
        if type(doc) is not dict:
            raise Unavailable("billing response invalid")
        return doc
    except (OSError, http.client.HTTPException) as error:
        raise TryLater("billing transport unavailable") from error
    finally:
        conn.close()


def cents_for(value, currency, *, negative=False):
    # The Fal prepaid account uses USD. Azure money may be any supported
    # ISO currency, but this initial Studio contract represents only USD cents.
    if (not isinstance(currency, str) or not CURRENCY.fullmatch(currency) or currency != "USD"
            or type(value) not in {int, Decimal}):
        raise Unavailable("unrecognized billing money")
    amount = Decimal(value)
    if (not amount.is_finite() or amount.copy_abs() > MAX_CENTS // 100 or (not negative and amount < 0)
            or (amount and amount.adjusted() < -18)):
        raise Unavailable("billing amount outside supported range")
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def fal_read(scope, key, *, send=request_json):
    if not isinstance(key, str) or not _SECRET.fullmatch(key):
        raise Unavailable("billing credential rejected")
    doc = send("GET", FAL_HOST, FAL_PATH, "Key " + key)
    credits = doc.get("credits")
    if doc.get("username") != scope or type(credits) is not dict:
        raise Unavailable("Fal account unverified")
    currency = credits.get("currency")
    return cents_for(credits.get("current_balance"), currency), currency


def azure_read(scope, token, *, send=request_json):
    target = f"/subscriptions/{scope}/providers/Microsoft.CostManagement/query"
    doc = send("POST", ARM_HOST, target + "?api-version=" + ARM_VERSION, "Bearer " + token, body=AZURE_QUERY)
    result_id = doc.get("id")
    # Bind the result to the exact configured subscription, never a billing
    # account, resource group or a scope the browser supplies.
    if not isinstance(result_id, str):
        raise Unavailable("Azure subscription unverified")
    root, _, result_name = result_id.lower().rpartition("/")
    if root != target.lower() or not uuid_text(result_name):
        raise Unavailable("Azure subscription unverified")
    properties = doc.get("properties")
    if (type(properties) is not dict or "nextLink" not in properties or properties["nextLink"] is not None
            or type(properties.get("columns")) is not list or type(properties.get("rows")) is not list
            or len(properties["rows"]) != 1):
        raise Unavailable("Azure total missing or incomplete")
    columns, row = properties["columns"], properties["rows"][0]
    if len(columns) != 2 or type(row) is not list or len(row) != 2:
        raise Unavailable("Azure total shape unexpected")
    values = {}
    for column, value in zip(columns, row):
        if type(column) is not dict or type(column.get("name")) is not str or column["name"] in values:
            raise Unavailable("Azure total columns unexpected")
        values[column["name"]] = (column.get("type"), value)
    if (set(values) != {"PreTaxCost", "Currency"} or values["PreTaxCost"][0] != "Number"
            or values["Currency"][0] != "String"):
        raise Unavailable("Azure cost units unverified")
    amount, currency = values["PreTaxCost"][1], values["Currency"][1]
    return cents_for(amount, currency, negative=True), currency


def vault_read(vault, version, environment, token, *, send=request_json):
    host = f"{vault}.vault.azure.net"
    path = f"/secrets/studio-fal-credit-reader-{environment}/{version}"
    doc = send("GET", host, path + "?api-version=7.4", "Bearer " + token)
    if doc.get("id") != f"https://{host}{path}":
        raise Unavailable("Fal credential version unverified")
    return doc.get("value")


def config(env, source):
    environment = checked_environment(env.get("STUDIO_BILLING_ENV"))
    scope = checked_scope(source, env.get("STUDIO_BILLING_FAL_ACCOUNT" if source == "fal"
                                          else "STUDIO_BILLING_AZURE_SUBSCRIPTION"))
    account = checked_account(env.get("STUDIO_BILLING_STORAGE_ACCOUNT"))
    identity = checked_identity(env.get("AZURE_CLIENT_ID"))
    vault = version = None
    if source == "fal":
        vault = env.get("STUDIO_BILLING_FAL_VAULT", "")
        version = env.get("STUDIO_BILLING_FAL_SECRET_VERSION", "")
        if (not re.fullmatch(r"[a-z][a-z0-9-]{1,22}[a-z0-9]", vault, re.ASCII)
                or "--" in vault or not re.fullmatch(r"[a-f0-9]{32}", version, re.ASCII)):
            raise ValueError("billing Key Vault or version invalid")
    return source, environment, scope, account, identity, vault, version


def observe(source, environment, scope, checked, load):
    try:
        cents, currency = load()
    except Unavailable:
        value = None
    else:
        value = snapshot(source, environment, scope, checked, cents, currency)
    return encode(source, environment, scope, checked, value), value is not None


def publish(client, raw, checked):
    stamp = as_stamp(checked)
    try:
        prior = client.get_blob_properties(timeout=5, logging_enable=False)
    except ResourceNotFoundError:
        client.upload_blob(raw, overwrite=False, metadata={"checked": stamp}, timeout=5, logging_enable=False)
        return True
    previous = (prior.metadata or {}).get("checked")
    if not isinstance(previous, str) or previous >= stamp:
        return False
    client.upload_blob(raw, overwrite=True, etag=prior.etag, match_condition=MatchConditions.IfNotModified,
                       metadata={"checked": stamp}, timeout=5, logging_enable=False)
    return True


def run(settings):
    source, environment, scope, account, identity, vault, version = settings
    checked = utc_now()
    # Use a per-slot create-only marker to keep repeat starts/restarts from
    # querying upstream again. A damaged/uncertain start holds until next slot.
    slot = checked.strftime("%Y-%m-%d") if source == "azure" else checked.strftime("%Y-%m-%d-%H") + f"-{checked.minute // 15}"
    with ExitStack() as stack:
        container = stack.enter_context(open_billing_container(account, environment, identity))
        with container.get_blob_client(f"slots/{source}/{slot}") as marker:
            try:
                marker.upload_blob(b"1", overwrite=False, timeout=5, logging_enable=False)
            except ResourceExistsError:
                return "already_checked"
        credential = stack.enter_context(ManagedIdentityCredential(client_id=identity))
        if source == "azure":
            load = lambda: azure_read(scope, credential.get_token(ARM_SCOPE).token)
        else:
            def load():
                return fal_read(scope, vault_read(vault, version, environment,
                                                 credential.get_token("https://vault.azure.net/.default").token))
        raw, available = observe(source, environment, scope, checked, load)
        # Reject a reading that crossed into a different Azure calendar month.
        if source == "azure" and utc_now().date().replace(day=1) != checked.date().replace(day=1):
            return "period_changed"
        with container.get_blob_client(f"{source}.json") as client:
            if not publish(client, raw, checked):
                return "newer_snapshot_held"
        return "available" if available else "unavailable"


def main(args=None):
    args = sys.argv[1:] if args is None else args
    if len(args) != 2 or args[0] not in {"--check", "--run"} or args[1] not in {"fal", "azure"}:
        print("billing_configuration_required")
        return 2
    if os.getenv("ENABLE_STUDIO_BILLING_COLLECTOR") != "true":
        print("billing_collector_disabled")
        return 2
    try:
        settings = config(os.environ, args[1])
        outcome = "configuration_ok" if args[0] == "--check" else run(settings)
    except (ValueError, AzureError, OSError, http.client.HTTPException):
        print("billing_collection_held")
        return 1
    print("billing_collection_" + outcome)
    return 0 if outcome in {"configuration_ok", "available", "already_checked", "newer_snapshot_held"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
