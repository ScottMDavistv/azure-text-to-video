"""Offline construction of exact read-only discovery targets, not an ARM client.

The manifest is private operator input; it includes resource IDs, but no
credentials. It does not infer writer coverage, closure, or CAS support.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import parse_qsl, urlsplit

from v44_hosted_restore import RestoreHeld, read_plan

_ARM = "https://management.azure.com"
_VERSION = "2025-07-01"
_GROUP = re.compile(
    r"/subscriptions/[0-9a-f-]{36}/resourceGroups/[A-Za-z0-9_.()-]{1,90}",
    re.ASCII,
)


@dataclass(frozen=True)
class Read:
    name: str
    path: str
    paged: bool = False

    @property
    def url(self) -> str:
        return f"{_ARM}{self.path}?api-version={_VERSION}"


def requests_for_plan(raw: bytes, independently_approved_sha256: str) -> tuple[Read, ...]:
    """Require a valid independently pinned plan; output GET targets only."""
    plan = read_plan(raw, independently_approved_sha256)
    apps = {p.resource_id for route in (plan.forward, plan.quiesced, plan.restored)
            for p in (route.gateway, route.api)}
    revisions = {(p.resource_id, p.revision)
                 for route in (plan.forward, plan.quiesced, plan.restored)
                 for p in (route.gateway, route.api)}
    groups = {rid.split("/providers/", 1)[0] for rid in apps.union(plan.worker_ids)}
    if not all(_GROUP.fullmatch(group) for group in groups):
        raise RestoreHeld("invalid ARM discovery scope")
    base = "/providers/Microsoft.App"
    return tuple(
        [Read("list-apps", group + base + "/containerApps", True) for group in sorted(groups)]
        + [Read("list-jobs", group + base + "/jobs", True) for group in sorted(groups)]
        + [item for app in sorted(apps)
           for item in (Read("get-app", app), Read("list-revisions", app + "/revisions", True))]
        + [Read("get-revision", app + "/revisions/" + rev) for app, rev in sorted(revisions)]
        + [item for worker in sorted(plan.worker_ids)
           for item in (Read("get-job", worker), Read("list-executions", worker + "/executions", True))]
    )


def next_page(read: Read, next_link: str | None, seen: set[str]) -> str | None:
    """Validate a continuation before transport; HOLD on unknown query shape.

    Absence means enumeration ended only after a successful validated page.
    A client must disable redirects, cap body size, and enforce exact response
    scope for every row before claiming a particular listing is complete.
    """
    if next_link is None:
        return None
    if (not read.paged or type(next_link) is not str or len(next_link) > 16384
            or not next_link.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in next_link)
            or next_link in seen or len(seen) >= 128 or "#" in next_link
            or "\\" in next_link):
        raise RestoreHeld("unsafe ARM pagination")
    try:
        original = urlsplit(next_link)
        query = parse_qsl(original.query, strict_parsing=True, max_num_fields=2,
                          errors="strict")
    except ValueError:
        raise RestoreHeld("unsupported ARM continuation format") from None
    if (original.scheme != "https" or original.netloc != "management.azure.com"
            or original.path != read.path or len(query) != 2):
        raise RestoreHeld("unexpected ARM continuation scope")
    fields = dict(query)
    token = fields.get("$skiptoken")
    if (fields.get("api-version") != _VERSION or not token
            or not token.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in token)):
        raise RestoreHeld("unsupported ARM continuation format")
    return next_link
