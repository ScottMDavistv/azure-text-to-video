"""R184: the one deployment inventory (step-2b H1 / step-2c), shared by the writer and its callers.

Dependency-free so a deployed program (worker, jobs) can check its own writer's entry without
loading the writer service. Moved unchanged from ledger_writer_service in step 3h2."""
import hashlib
import json
from uuid import UUID

SYNTHETIC_PREFIX = "synthetic-"


def _guid(v):
    try:
        return isinstance(v, str) and str(UUID(v)) == v
    except ValueError:
        return False


def _api_uri(v):
    return isinstance(v, str) and v.startswith("api://") and _guid(v[6:])


INVENTORY_KEYS = {"account", "environment", "audience", "identity", "storageAccount", "table", "synthetic"}


def validate_inventory(inventory):
    """Step-2c Medium: ONE deployment inventory, the single source every writer is generated from.

    Each entry binds a provider billing account fingerprint, an environment, the writer's token
    audience (api://<app id>), its managed identity, and its storage account and table. Rules:
    - every audience, identity and (storage account, table) appears once;
    - a real billing account appears in exactly one entry, in one environment: one real balance
      is never split across ledgers;
    - rehearsal entries are synthetic: ``synthetic: true`` and an account that starts with
      ``synthetic-``; a real fingerprint never carries that prefix.
    Returns the canonical sha256 digest, which every writer reports on /healthz so a deployment
    check can prove all writers run the same inventory."""
    if not isinstance(inventory, list) or not inventory:
        raise ValueError("inventory must be a non-empty list")
    seen = {"audience": set(), "identity": set(), "table": set(), "pair": set(), "real": set()}
    for e in inventory:
        if not isinstance(e, dict) or set(e) != INVENTORY_KEYS:
            raise ValueError("inventory entry fields")
        if not (all(isinstance(e[k], str) and e[k] for k in INVENTORY_KEYS - {"synthetic"})
                and type(e["synthetic"]) is bool and _api_uri(e["audience"]) and _guid(e["identity"])):
            raise ValueError("inventory entry values")
        if e["synthetic"] != e["account"].startswith(SYNTHETIC_PREFIX):
            raise ValueError("synthetic entries, and only they, use a synthetic- account")
        for key, value in (("audience", e["audience"]), ("identity", e["identity"]),
                           ("table", (e["storageAccount"], e["table"])), ("pair", (e["account"], e["environment"]))):
            if value in seen[key]:
                raise ValueError(f"inventory: duplicate {key}")
            seen[key].add(value)
        if not e["synthetic"]:
            if e["account"] in seen["real"]:
                raise ValueError("a real billing account is mapped to more than one ledger")
            seen["real"].add(e["account"])
    canon = json.dumps(sorted(inventory, key=lambda e: (e["account"], e["environment"])),
                       sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def entry_for(inventory, account, environment):
    """The inventory entry for (account, environment), or None. Call validate_inventory first."""
    found = [e for e in inventory if e["account"] == account and e["environment"] == environment]
    return found[0] if len(found) == 1 else None


def verify_before_real_dispatch(inventory, healthz):
    """R184 v3 §20 B5, the deployment check before any real dispatch: one fence per real Fal billing
    account. ``healthz`` maps each deployed writer's audience to its /healthz body. Passes only if:
    - the inventory is valid (each real account in exactly one entry, see validate_inventory);
    - every inventory writer answered, and no writer outside the inventory did;
    - every writer reports this exact inventory digest and the v3 protocol.
    Returns the digest; raises ValueError naming the first failure (no secrets)."""
    digest = validate_inventory(inventory)
    expected = {e["audience"] for e in inventory}
    if not isinstance(healthz, dict) or set(healthz) != expected:
        raise ValueError("B5: the deployed writers are not exactly the inventory's writers")
    for audience in sorted(expected):
        body = healthz[audience]
        if not isinstance(body, dict) or body.get("ok") is not True or body.get("inventory") != digest:
            raise ValueError("B5: a writer reports another inventory")
        if not str(body.get("protocol", "")).startswith("3"):
            raise ValueError("B5: a writer is not on protocol v3")
    return digest
