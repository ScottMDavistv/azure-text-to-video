"""R4 A18 (ChatGPT re-review R4-01): build and check the window's teardown manifest.

Offline only: reads JSON files the owner scripts produced with read-only `az`
commands; makes no Azure call and deletes nothing.

Usage:
  python scripts/a18_teardown_manifest.py PRE_APPLY.json OUTPUTS.json POST_APPLY.json \
      ROLLBACK.json RETIREMENT.json [APP_OUTPUTS.json ...] > r4-a18-resource-ids.json
  python scripts/a18_teardown_manifest.py preflight PRE_APPLY.json PREEXISTING.json

APP_OUTPUTS.json (pre-review M-3): outputs of the window's app deployments
(backend-app.bicep for ca-textvideo-api-priv, synthetic-worker-job.bicep for
caj-textvideo-synthetic-priv). Their createdResourceIds join windowCreated with
the same pre/post and ownership-tag checks, so teardown removes the apps
before the environment.

preflight (before what-if): PREEXISTING.json is the preexistingDnsZones list
that will be passed to the template. Refuses if a private DNS zone the
template would create already exists but is not listed.

- PRE_APPLY.json:  `az resource list -g rg-textvideo-dev -o json` taken BEFORE apply.
- OUTPUTS.json:    the private-network deployment's outputs (`az deployment group show
                   --query properties.outputs`).
- POST_APPLY.json: `az resource list -g rg-textvideo-dev -o json` taken AFTER apply.
- ROLLBACK.json:   list of resource IDs that are the rollback target (old API app, its
                   jobs, the old environment). Never deleted by the window.
- RETIREMENT.json: list of resource IDs proposed for retirement after the window
                   (separately approved deletions). May be [].

The manifest has three disjoint allowlists:
- protected:     never deleted (template protectedResourceIds + rollback targets);
- windowCreated: may be deleted at window teardown;
- retirement:    may be deleted only after the in-window rollback proof (D: Q3),
                 each deletion still separately approved.

Refusals (exit 1, nothing written to stdout but the refusal):
- a windowCreated ID existed before apply (unexpected reuse, e.g. a shared DNS zone);
- a windowCreated ID is missing after apply, or lacks this window's ownership tags
  (release = r4-a18 and the windowEndUtc the template output);
- any overlap between protected, windowCreated and retirement;
- a retirement ID that is a rollback target or did not exist before apply.
"""
import json
import sys

CREATED_OUTPUTS = ("createdResourceIds", "createdPrivateEndpointIds", "createdPrivateDnsZoneIds",
                   "createdDnsZoneLinkIds")


class ManifestRefused(Exception):
    pass


def _value(outputs, name):
    item = outputs.get(name)
    if isinstance(item, dict) and "value" in item:
        item = item["value"]
    return item


def _ids(items, what):
    if not isinstance(items, list) or not all(isinstance(x, str) and x.startswith("/subscriptions/")
                                              for x in items):
        raise ManifestRefused(f"{what} must be a list of full resource IDs")
    return items


def _key(resource_id):
    return resource_id.rstrip("/").lower()


TEMPLATE_ZONES = ("privatelink.blob.core.windows.net", "privatelink.table.core.windows.net",
                  "privatelink.queue.core.windows.net", "privatelink.vaultcore.azure.net",
                  "privatelink.azurecr.io")


def preflight(pre_apply, preexisting):
    """Refuse an apply that would PUT (and re-tag) a zone that already exists."""
    if not isinstance(preexisting, list) or not all(isinstance(z, str) for z in preexisting):
        raise ManifestRefused("preexistingDnsZones must be a list of zone names")
    listed = {z.lower() for z in preexisting}
    existing = {r["id"].rstrip("/").split("/")[-1].lower() for r in pre_apply
                if "/providers/microsoft.network/privatednszones/" in r["id"].lower()
                and "/virtualnetworklinks/" not in r["id"].lower()}
    missing = sorted((existing & set(TEMPLATE_ZONES)) - listed)
    if missing:
        raise ManifestRefused(f"Zone exists but is not in preexistingDnsZones: {missing[0]}")
    stray = sorted(listed - existing)
    if stray:
        raise ManifestRefused(f"Listed as pre-existing but not found: {stray[0]}")
    return {"result": "PASS", "preexistingDnsZones": sorted(listed)}


def build_manifest(pre_apply, outputs, post_apply, rollback, retirement, app_outputs=()):
    pre = {_key(r["id"]): r for r in pre_apply}
    post = {_key(r["id"]): r for r in post_apply}
    window_end = _value(outputs, "windowEndUtc")
    if not isinstance(window_end, str) or len(window_end) != 20:
        raise ManifestRefused("Deployment outputs lack windowEndUtc")

    created = []
    for name in CREATED_OUTPUTS:
        created += _ids(_value(outputs, name) or [], name)
    for extra in app_outputs:
        created += _ids(_value(extra, "createdResourceIds") or [], "app createdResourceIds")
        if _value(extra, "windowEndUtc") != window_end:
            raise ManifestRefused("App deployment belongs to a different window")
    protected = _ids(_value(outputs, "protectedResourceIds") or [], "protectedResourceIds")
    rollback = _ids(rollback, "rollback targets")
    retirement = _ids(retirement, "retirement candidates")

    sets = {"protected": {_key(x) for x in protected + rollback},
            "windowCreated": {_key(x) for x in created},
            "retirement": {_key(x) for x in retirement}}
    names = list(sets)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            overlap = sets[a] & sets[b]
            if overlap:
                raise ManifestRefused(f"{a} and {b} overlap: {sorted(overlap)[0]}")
    for rid in sets["windowCreated"]:
        if rid in pre:
            raise ManifestRefused(f"Existed before apply, so not created by this window: {rid}")
        found = post.get(rid)
        # DNS zone links are child resources `az resource list` does not show.
        # They are tagged and named for this window's VNet; check the name.
        if "/virtualnetworklinks/" in rid:
            if not rid.endswith("/link-vnet-textvideo-dev"):
                raise ManifestRefused(f"Zone link is not this window's: {rid}")
            continue
        if found is None:
            raise ManifestRefused(f"Created resource missing after apply: {rid}")
        tags = found.get("tags") or {}
        if tags.get("release") != "r4-a18" or tags.get("windowEndUtc") != window_end:
            raise ManifestRefused(f"Created resource lacks this window's ownership tags: {rid}")
    for rid in sets["retirement"]:
        if rid not in pre:
            raise ManifestRefused(f"Retirement candidate did not exist before the window: {rid}")
    return {"windowEndUtc": window_end,
            "protected": sorted(sets["protected"]),
            "rollbackTargets": sorted(_key(x) for x in rollback),
            "windowCreated": sorted(sets["windowCreated"]),
            "retirement": sorted(sets["retirement"]),
            "retirementRequires": "in-window rollback proof passed, then one approval per deletion"}


def _load(path):
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


def main(argv):
    try:
        if len(argv) == 4 and argv[1] == "preflight":
            print(json.dumps(preflight(_load(argv[2]), _load(argv[3]))))
            return 0
        if len(argv) < 6:
            print(__doc__, file=sys.stderr)
            return 2
        loaded = [_load(path) for path in argv[1:6]]
        manifest = build_manifest(*loaded, app_outputs=[_load(path) for path in argv[6:]])
    except ManifestRefused as exc:
        print(json.dumps({"result": "REFUSED", "reason": str(exc)}))
        return 1
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
