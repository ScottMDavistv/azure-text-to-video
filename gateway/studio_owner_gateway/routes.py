"""The complete list of project-read routes this gateway will forward.

Anything not matched here is refused before a connection is opened. There is
no write route, no admin route and no pass-through fallback.
"""

import re
from dataclasses import dataclass

UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UUID_ONLY = re.compile(UUID_RE + r"\Z")
# Exactly these fields, in this order, on the owner-bound job-list GET only.
RECENT_QUERY_BYTES = 2140
_RECENT_JOB_QUERY = re.compile(
    rf"history=recent(?:&before=(?:[0-9]{{20}}|n)-{UUID_RE})?(?:&resume=[A-Za-z0-9_-]{{1,2048}})?\Z"
)


@dataclass(frozen=True)
class Route:
    name: str
    pattern: re.Pattern
    project_bound: bool   # the path carries a project ID that must be the bound one
    kind: str             # "json" or "video"
    query: str | None     # legacy one-parameter contract, if any


ROUTES = (
    Route("studio-projects", re.compile(r"/projects/studio-projects\Z"), False, "json", None),
    Route("job-list", re.compile(rf"/projects/(?P<project>{UUID_RE})/jobs\Z"), True, "json", "after"),
    Route("job-read", re.compile(rf"/projects/(?P<project>{UUID_RE})/jobs/{UUID_RE}\Z"), True, "json", None),
    Route("video-metadata", re.compile(rf"/projects/(?P<project>{UUID_RE})/jobs/{UUID_RE}/video/metadata\Z"),
          True, "json", None),
    Route("video", re.compile(rf"/projects/(?P<project>{UUID_RE})/jobs/{UUID_RE}/video\Z"), True, "video", None),
    Route("vocabulary", re.compile(rf"/projects/(?P<project>{UUID_RE})/vocabulary\Z"), True, "json", None),
)

READ_METHODS = frozenset({"GET"})


class RouteRefused(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def is_project_path(path):
    return path == "/projects" or path.startswith("/projects/")


def match(method, path, query, *, read_routes=ROUTES):
    """Return (route, project_id or None) or raise RouteRefused.

    Order matters: a write is refused on method alone, before identity is
    examined and before any route lookup that could reach the upstream.
    """
    if method not in READ_METHODS:
        raise RouteRefused(405, "writes are closed in this build")
    for route in read_routes:
        found = route.pattern.match(path)
        if not found:
            continue
        if query:
            if route.query is None:
                raise RouteRefused(400, "query not allowed")
            name, sep, value = query.partition("=")
            recent_list = route.name == "job-list" and _RECENT_JOB_QUERY.fullmatch(query)
            if not recent_list and (name != route.query or not sep or not _UUID_ONLY.match(value)):
                raise RouteRefused(400, "query not allowed")
        project = found.groupdict().get("project")
        return route, project
    raise RouteRefused(404, "route not available")
