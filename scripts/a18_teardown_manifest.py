"""R4 A18 (ChatGPT re-review R4-01): build and check the window's teardown manifest.

Offline only: reads JSON files the owner scripts produced with read-only `az`
commands; makes no Azure call and deletes nothing.

Usage:
  python scripts/a18_teardown_manifest.py PRE_APPLY.json OUTPUTS.json POST_APPLY.json \
      ROLLBACK.json RETIREMENT.json > r4-a18-resource-ids.json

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


def build_manifest(pre_apply, outputs, post_apply, rollback, retirement):
    pre = {_key(r["id"]): r for r in pre_apply}
    post = {_key(r["id"]): r for r in post_apply}
    window_end = _value(outputs, "windowEndUtc")
    if not isinstance(window_end, str) or len(window_end) != 20:
        raise ManifestRefused("Deployment outputs lack windowEndUtc")

    created = []
    for name in CREATED_OUTPUTS:
        created += _ids(_value(outputs, name) or [], name)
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
        # DNS zone links are child resources not listed by `az resource list`;
        # their parent zone and the VNet carry the ownership check.
        if "/virtualnetworklinks/" in rid:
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


def main(argv):
    if len(argv) != 6:
        print(__doc__, file=sys.stderr)
        return 2
    loaded = []
    for path in argv[1:]:
        with open(path, encoding="utf-8-sig") as handle:
            loaded.append(json.load(handle))
    try:
        manifest = build_manifest(*loaded)
    except ManifestRefused as exc:
        print(json.dumps({"result": "REFUSED", "reason": str(exc)}))
        return 1
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
