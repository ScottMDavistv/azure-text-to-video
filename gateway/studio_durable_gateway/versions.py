"""Release 5.4 part 2: versions of a finished video at the gateway. Off unless STUDIO_ENABLE_FILM_VERSIONS=true.

Only the shapes below pass, in both directions. The gateway decides nothing about money or settings; the private API
checks everything again. No storage name, ETag or error text of the API leaves it.
"""
import base64
import re

from studio_owner_gateway import routes
from studio_owner_gateway.config import canonical_uuid

ID, SHA = routes.UUID_RE, r"[0-9a-f]{64}"
LOGO = "lv-logo"
MUTATIONS = (
    (re.compile(rf"/projects/(?P<project>{ID})/film-logos\Z"), LOGO, 201),
    (re.compile(rf"/projects/(?P<project>{ID})/film-logos/(?P<job>{SHA})/treated\Z"), "lv-logo-treated", 201),
    (re.compile(rf"/projects/(?P<project>{ID})/film-versions/preview\Z"), "lv-version-preview", 200),
    (re.compile(rf"/projects/(?P<project>{ID})/film-versions\Z"), "lv-version", 202),
)
BODY_LIMITS = {LOGO: 5 * 1024 * 1024, "lv-logo-treated": 1024, "lv-version-preview": 16 * 1024, "lv-version": 16 * 1024}
_ONE = rf"/projects/(?P<project>{ID})/film-versions/{ID}"
FILE = routes.Route("lv-version-file", re.compile(_ONE + r"/file\Z"), True, "video", None)
READS = (routes.Route("lv-version-list", re.compile(rf"/projects/(?P<project>{ID})/film-versions\Z"), True, "json", None),
         routes.Route("lv-version-read", re.compile(_ONE + r"\Z"), True, "json", None),
         routes.Route("lv-version-stills", re.compile(_ONE + r"/stills\Z"), True, "json", None), FILE)
NAMES = frozenset(BODY_LIMITS) | {"lv-version-list", "lv-version-read", "lv-version-stills"}
REASONS = frozenset({
    "logo_invalid", "logo_too_large", "logo_too_small", "logo_empty", "logo_background_not_plain", "logo_missing", "logo_changed", "logo_settings_invalid",
    "logo_time_invalid", "logo_times_overlap", "logo_too_tall", "film_missing", "film_changed", "confirm_mismatch", "approval_too_late", "price_changed",
    "price_too_old", "daily_limit_reached", "preview_limit_reached", "settings_changed", "storage_full", "version_id_used", "settings_too_large"})
_ENDED = REASONS | {"media_refused", "took_too_long", "film_unreadable", "film_unexpected", "version_unexpected", "stopped_too_often", "storage_unavailable",
                    "not_enough_disk", "published_too_late"}
STATES = frozenset({"intent", "approved", "expired", "ready", "failed"})
KINDS = ("film", "stills")
_SHOWN = {"start_ms", "end_ms", "position", "width_percent", "fade_in_ms", "fade_out_ms", "black_from_ms", "black_to_ms"}
_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "center")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00\Z")


def _whole(v, high=10**14):
    return type(v) is int and 0 <= v <= high


def _sha(v):
    return type(v) is str and re.fullmatch(SHA, v) is not None


def _need(ok):
    if not ok:
        raise ValueError("unexpected version document")


def _appearance(a):
    return (type(a) is dict and set(a) == _SHOWN and a["position"] in _POSITIONS and all(_whole(a[k], 10**6) for k in _SHOWN - {"position", "black_from_ms", "black_to_ms"})
            and all(a[k] is None or _whole(a[k], 10**6) for k in ("black_from_ms", "black_to_ms")))


def _appearances(rows):
    return type(rows) is list and 1 <= len(rows) <= 3 and all(map(_appearance, rows))


def payload_ok(name, d):
    if name == "lv-logo-treated":
        return set(d) == {"remove_background", "white"} and all(type(v) is bool for v in d.values())
    keys = {"kind", "quote_id", "logo"} | ({"version_id", "settings_digest", "maximum_micro"} if name == "lv-version" else set())
    return (name in ("lv-version-preview", "lv-version") and set(d) == keys and d["kind"] in KINDS and bool(canonical_uuid(d["quote_id"])) and type(d["logo"]) is dict
            and set(d["logo"]) == {"image", "appearances"} and _sha(d["logo"]["image"]) and _appearances(d["logo"]["appearances"])
            and (name != "lv-version" or (bool(canonical_uuid(d["version_id"])) and _sha(d["settings_digest"]) and _whole(d["maximum_micro"]))))


def _logo(d):
    _need(type(d) is dict and set(d) == {"image", "width", "height", "light"} and _sha(d["image"]) and all(_whole(d[k], 1280) for k in ("width", "height", "light")))
    return d


def _settings(d):
    _need(type(d) is dict and set(d) == {"logo"} and type(d["logo"]) is dict)
    _logo({k: v for k, v in d["logo"].items() if k != "appearances"})
    _need(_appearances(d["logo"].get("appearances")))
    return d


def _money(d):
    _need(type(d) is dict and set(d) == {"spent_micro", "reserved_micro", "daily_micro", "preview_spent_micro", "preview_reserved_micro",
                                           "preview_daily_micro", "stored_bytes", "storage_bytes"} and all(map(_whole, d.values())))
    return d


def _notes(d):
    ok = lambda rows: type(rows) is list and len(rows) <= 60 and all(  # noqa: E731
        type(r) is dict and set(r) == {"appearance", "at_ms"} and all(_whole(v, 10**6) for v in r.values()) for r in rows)
    _need(d is None or (type(d) is dict and set(d) == {"cuts", "hard_to_see"} and ok(d["cuts"]) and ok(d["hard_to_see"])))
    return d


def _version(d):
    _need(type(d) is dict and set(d) == {"version_id", "kind", "quote_id", "seconds", "state", "reason", "created_at", "ended_at", "maximum_micro", "settings",
                                         "settings_digest", "notes", "files"}
          and bool(canonical_uuid(d["version_id"])) and bool(canonical_uuid(d["quote_id"])) and d["kind"] in KINDS and _whole(d["seconds"], 3600)
          and d["state"] in STATES and (d["reason"] is None or d["reason"] in _ENDED) and type(d["created_at"]) is str and _TIME.fullmatch(d["created_at"]) is not None
          and (d["ended_at"] is None or (type(d["ended_at"]) is str and _TIME.fullmatch(d["ended_at"]) is not None)) and _whole(d["maximum_micro"])
          and _sha(d["settings_digest"]) and type(d["files"]) is list and len(d["files"]) <= 9 and (d["state"] == "ready") == bool(d["files"])
          and all(type(f) is dict and set(f) == {"name", "type", "size_bytes", "sha256"} and type(f["name"]) is str and re.fullmatch(r"version\.mp4|still-[1-9]\.jpg", f["name"])
                  and f["type"] in ("video/mp4", "image/jpeg") and _whole(f["size_bytes"]) and _sha(f["sha256"]) for f in d["files"]))
    _settings(d["settings"])
    _notes(d["notes"])
    return d


def receipt(name, d, sent):
    """The API's answer to a write, checked against what was asked."""
    if name in (LOGO, "lv-logo-treated"):
        return _logo(d)
    if name == "lv-version-preview":
        _need(set(d) == {"kind", "quote_id", "seconds", "settings", "settings_digest", "maximum_micro", "money"} and _sha(d["settings_digest"])
              and _whole(d["maximum_micro"]) and _whole(d["seconds"], 3600))
        _money(d["money"])
        _settings(d["settings"])
    else:
        _version(d)
        _need((d["version_id"], d["settings_digest"], d["maximum_micro"]) == (sent["version_id"], sent["settings_digest"], sent["maximum_micro"]))
    logo = d["settings"]["logo"]
    _need((d["kind"], d["quote_id"], logo["image"], logo["appearances"]) == (sent["kind"], sent["quote_id"], sent["logo"]["image"], sent["logo"]["appearances"]))
    return d


def read(name, d):
    if name == "lv-version-list":
        _need(set(d) == {"versions", "money"} and type(d["versions"]) is list and len(d["versions"]) <= 200)
        _money(d["money"])
        for v in d["versions"]:
            _version(v)
        _need(len({v["version_id"] for v in d["versions"]}) == len(d["versions"]))
        return d
    if name == "lv-version-read":
        return _version(d)
    _need(name == "lv-version-stills" and set(d) == {"version_id", "stills"} and bool(canonical_uuid(d["version_id"])) and type(d["stills"]) is list and 1 <= len(d["stills"]) <= 9)
    for s in d["stills"]:
        _need(type(s) is dict and set(s) == {"name", "jpeg"} and type(s["name"]) is str and re.fullmatch(r"still-[1-9]\.jpg", s["name"]) and type(s["jpeg"]) is str)
        _need(base64.b64decode(s["jpeg"], validate=True)[:3] == b"\xff\xd8\xff")
    return d
