"""Release 5.5 (R220): the private list of saved clips at the gateway. Off unless STUDIO_ENABLE_SEGMENT_LIBRARY=true.

Only the shapes below pass, in both directions. No address, storage name, ETag or error text of the API leaves it.
"""
import re

from studio_durable_gateway.versions import _need, _sha, _time, _whole
from studio_owner_gateway import routes
from studio_owner_gateway.config import canonical_uuid

ID = routes.UUID_RE
_CLIP = rf"/projects/(?P<project>{ID})/film-segments/(?P<job>{ID})/[1-9][0-9]?"
MUTATIONS = ((re.compile(_CLIP + r"/bin\Z"), "lv-segment-bin", 200), (re.compile(_CLIP + r"/back\Z"), "lv-segment-back", 200))
NO_BODY = frozenset({"lv-segment-back"})
BODY_LIMITS = {"lv-segment-bin": 1024, "lv-segment-back": 0}
FILE = routes.Route("lv-segment-file", re.compile(_CLIP + r"/file\Z"), True, "video", None)
READS = (routes.Route("lv-segment-list", re.compile(rf"/projects/(?P<project>{ID})/film-segments\Z"), True, "json", None),
         routes.Route("lv-segment-video", re.compile(rf"/projects/(?P<project>{ID})/film-segments/{ID}\Z"), True, "json", None),
         routes.Route("lv-segment-uses", re.compile(_CLIP + r"/uses\Z"), True, "json", None), FILE)
NAMES = frozenset(BODY_LIMITS) | {"lv-segment-list", "lv-segment-video", "lv-segment-uses"}
REASONS = frozenset({"segment_missing", "segment_gone", "segment_in_use", "segment_in_bin", "segment_not_in_bin", "segment_unproven", "segment_not_checked", "confirm_mismatch"})
STATES = ("saved", "binned", "gone", "missing", "not_saved")


def payload_ok(name, d):
    return d == {} if name in NO_BODY else name in BODY_LIMITS and set(d) == {"confirm"} and _sha(d["confirm"])


def _maybe(check, v):
    return v is None or check(v)


def _clip(d):
    _need(type(d) is dict and set(d) == {"position", "duration_s", "state", "size_bytes", "sha256", "saved_at", "until"} and _whole(d["position"], 99) and d["position"] > 0
          and _whole(d["duration_s"], 3600) and d["state"] in STATES and _maybe(_time, d["saved_at"]) and _maybe(_time, d["until"])
          and ((d["size_bytes"], d["sha256"], d["saved_at"]) == (None, None, None) if d["state"] == "not_saved" else
               _whole(d["size_bytes"]) and _sha(d["sha256"]) and d["saved_at"] is not None)
          and (d["until"] is None or d["state"] == "not_saved"))
    return d


def receipt(name, quote_id, d):
    """The clip as it is after the change, and no other answer."""
    _need(set(d) == {"quote_id", "clip"} and d["quote_id"] == quote_id)
    _need(_clip(d["clip"])["state"] in (("binned",) if name == "lv-segment-bin" else ("saved", "missing")))
    return d


def read(name, d):
    if name == "lv-segment-list":
        _need(set(d) - {"no_files", "ledger_cut"} == {"project_id", "as_of", "bytes", "videos", "left_out"} and d.get("no_files", True) is True and d.get("ledger_cut", True) is True and bool(canonical_uuid(d["project_id"])) and _time(d["as_of"]) and _whole(d["bytes"])
              and type(d["videos"]) is list and len(d["videos"]) <= 500 and _whole(d["left_out"])
              and all(type(v) is dict and set(v) == {"quote_id", "approved_at", "clips", "binned", "bytes", "newest_at"} and bool(canonical_uuid(v["quote_id"])) and _maybe(_time, v["approved_at"])
                      and _maybe(_time, v["newest_at"]) and _whole(v["clips"], 99) and _whole(v["binned"], 99) and _whole(v["bytes"]) for v in d["videos"])
              and len({v["quote_id"] for v in d["videos"]}) == len(d["videos"]))
        return d
    if name == "lv-segment-video":
        _need(set(d) == {"quote_id", "as_of", "clips"} and bool(canonical_uuid(d["quote_id"])) and _time(d["as_of"]) and type(d["clips"]) is list and len(d["clips"]) <= 99)
        positions = [_clip(c)["position"] for c in d["clips"]]
        _need(positions == sorted(set(positions)))
        return d
    _need(name == "lv-segment-uses" and set(d) == {"quote_id", "position", "used_by", "in_use", "confirm"} and bool(canonical_uuid(d["quote_id"])) and _whole(d["position"], 99)
          and type(d["in_use"]) is bool and _sha(d["confirm"]) and type(d["used_by"]) is list and len(d["used_by"]) <= 500
          and all(type(u) is dict and set(u) == {"quote_id", "finished_at"} and bool(canonical_uuid(u["quote_id"])) and _maybe(_time, u["finished_at"]) for u in d["used_by"]))
    return d
