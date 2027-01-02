"""Release 5.5 (R220): the private list of saved clips, and the bin.

STUDIO_SEGMENT_LIBRARY: "1" is on. Anything else, also missing, is off: no page and no change. Whether marks of the bin count does not
hang on this setting. The first mark ever writes one lasting row, ``library``, and every plan that wants a saved clip reads that row
first (review V12). So a setting that is lost, or an API of 5.5 that never had it, cannot overlook a mark. While the row was never
written, that read and one more are all that differs from 5.4.4. Both count only in the exact table that the install approved (``right_table``). A program of 5.4.4 does not know the row: it must be proven stopped before
the library is switched on, and must not come back while a clip is in the bin (``deploy/r55/README.md``).

A clip is one shot as Fal made it, saved by the joining job at the one path and under the one ETag that the ledger's receipt
names. This module reads those receipts and never changes one.

The bin is a mark, not a move. A clip in the bin stays where it is, byte for byte and under the same ETag, because the
receipt and every later plan that uses the clip name exactly that ETag: a copy that was moved away and back would be
another file to them. So giving it back is exact.

In 5.5 nothing is ever deleted (ADMIN, Jan 1, 2027): a clip stays in the bin until it is taken back. Really deleting is a later
step of its own. It needs the proof, right before it, that no plan can still use the clip, and an approval that outlasts one job.

- ``used``      never in the bin. The row is there because a plan that uses the clip was sent for approval (``reserve``).
- ``binned``    the owner put it there. No list offers it, no download and no new plan takes it. It can be given back.
- ``back``      given back: a clip like any other. Its history stays.
- ``deleting``, ``deleted``  nothing in 5.5 writes these two. They are kept for that later step, and count as not to be used already
                now, so that a program of 5.5 that comes back beside a later one never offers such a clip.

The record also says to anyone who finds no file that the owner wanted it so, and that it is not damage.

The bin and the approval of a plan exclude each other in this one row: an approval first writes its own name into it, the bin
changes only the row that it looked at before it asked who uses the clip. Whoever is second is refused, or looks again.

One row a clip, and one row an event that is written once with it, in a partition of their own in the versions table.
Amounts, prompts and addresses are in none of them.

A plan that holds a clip and that the ledger does not know may still be on its way. Time alone never frees the clip: the ledger
must say for good that this plan is closed. Once the plan's price has ended, the bin asks the ledger for exactly that (``settle``).
"""
import json
import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from ledger_client import COMMITTED, REFUSED

SETTING, FAL_DAYS, TABLE_ID = "STUDIO_SEGMENT_LIBRARY", "STUDIO_FAL_EXPIRY_DAYS", "STUDIO_VERSIONS_TABLE_ID"
PARTITION = "film-segments-v1"
USED, BINNED, BACK, DELETING, DELETED = "used", "binned", "back", "deleting", "deleted"
OUT = frozenset({BINNED, DELETING, DELETED})       # not to be used for anything new
ON_ITS_WAY = timedelta(hours=1)                    # so long after its price ended, a plan that the ledger does not know may be closed for good
LIBRARY = "library"                                # the lasting row: marks count from here on, in every program of 5.5
MAX_POSITION = 99
BUILDS_PAGE = 50                                   # the ledger's own page (fal_capacity_ledger.BUILDS_PAGE, which is not in the API's image); a test holds them equal
MOST = 500                                         # videos in one list
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CLIP = re.compile(rf"long-videos/(?P<project>{_UUID})/(?P<quote>{_UUID})/shots/(?P<position>\d{{3}})/(?P<bind>[0-9a-f]{{64}})\.mp4")


class SegmentRefused(RuntimeError):
    """A fixed reason only."""


class SegmentUncertain(RuntimeError):
    """No clear answer. Nothing may be concluded; read again."""


def _need(ok, reason):
    if not ok:
        raise SegmentRefused(reason)


def on(env):
    return env.get(SETTING) == "1"


_TABLE = re.compile(r"/subscriptions/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/resourceGroups/[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.Storage/storageAccounts/"
                    r"(?P<account>[a-z0-9]{3,24})/tableServices/default/tables/(?P<table>[A-Za-z][A-Za-z0-9]{2,62})")


def right_table(env):
    """The table that this program opens (``film_versions.open_table``) is exactly the one that the install approved: ``TABLE_ID`` is its
    whole Azure name, from the sealed plan. A table with the project's rows may still be a copy or an old one (review V12a). Without
    that name, or with another one: nobody knows, which is never "no clip was ever in the bin"."""
    named = _TABLE.fullmatch(env.get(TABLE_ID, ""))
    if named is None or (named["account"], named["table"]) != (env.get("STUDIO_VERSIONS_TABLE_ACCOUNT"), env.get("STUDIO_VERSIONS_TABLE")):
        raise SegmentUncertain("segments_unavailable")


def marks_count(env, table, project):
    """Was a clip ever put into the bin here? The lasting row says so, whatever this program's setting is. Asked for every plan that
    wants a saved clip. ``table``: a function. SegmentUncertain: nobody knows. Any answer, yes or no, needs the approved table
    (``right_table``). "Never" also needs this project's own budget row of the voice services in it. Every install writes that row,
    because it begins with their Stop."""
    right_table(env)
    rows = Bin(table())
    if rows.active():
        return True
    rows.at_home(project)
    return on(env)


def fal_days(env):
    """After how many days Fal drops its own copy, once that is switched on there; else None."""
    raw = env.get(FAL_DAYS, "")
    return int(raw) if re.fullmatch(r"[1-9]\d?", raw) else None


def canonical(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ------------------------------------------------------------------------------- the ledger's receipts
def _ledger(client, kind, body):
    got = client.read(kind, body)
    if got.kind == COMMITTED:
        return got.result
    if got.kind == REFUSED and got.code == "not_found":
        return None
    raise SegmentUncertain("segments_unavailable")


def receipt(client, project, quote_id, position):
    """The saved clip's own receipt, at the one path that it may name, or None."""
    r = _ledger(client, "archive", {"item_key": f"item:{quote_id}:{position - 1:03d}"})
    if r is None:
        return None
    _need(r["blobKey"] == f"long-videos/{project}/{quote_id}/shots/{position:03d}/{r['bindId']}.mp4" and CLIP.fullmatch(r["blobKey"]), "segment_unproven")
    return r


# ------------------------------------------------------------------------------- the bin's rows
def no_such_row(exc):
    """The table answered, and it has no such row. Only these two words of Azure say so. A missing table also answers 404, and so may
    something between us and the table: then nobody knows."""
    code = getattr(exc, "error_code", None)
    return getattr(code, "value", code) in ("ResourceNotFound", "EntityNotFound")


class Bin:
    def __init__(self, table, *, clock=lambda: datetime.now(timezone.utc)):
        self.t, self.clock = table, clock

    @staticmethod
    def key(quote_id, position):
        return f"clip:{quote_id}:{position:03d}"

    def read(self, quote_id, position):
        """(record or None, ETag, the table's own time of its last change)."""
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            row = self.t.get_entity(partition_key=PARTITION, row_key=self.key(quote_id, position), retry_total=0)
        except ResourceNotFoundError as exc:
            if not no_such_row(exc):
                raise SegmentUncertain("segments_unavailable") from None
            return None, None, None
        except AzureError:
            raise SegmentUncertain("segments_unavailable") from None
        return json.loads(row["doc"]), row.metadata["etag"], row.metadata.get("timestamp")

    def _there(self, partition, key):
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            self.t.get_entity(partition_key=partition, row_key=key, retry_total=0)
            return True
        except ResourceNotFoundError as exc:
            if not no_such_row(exc):
                raise SegmentUncertain("segments_unavailable") from None
            return False
        except AzureError:
            raise SegmentUncertain("segments_unavailable") from None

    def active(self):
        return self._there(PARTITION, LIBRARY)

    def at_home(self, project):
        """This is the table of the project's finished videos, and not an empty or another one."""
        from film_versions import PARTITION as VERSIONS
        if not self._there(VERSIONS, "budget:" + project):
            raise SegmentUncertain("segments_unavailable")

    def activate(self, project, who):
        """Before the first mark, for good. Nothing in this program takes it back."""
        from azure.core.exceptions import AzureError, ResourceExistsError
        if self.active():
            return
        self.at_home(project)                          # a mark in the wrong table would be seen by nobody
        try:
            self.t.create_entity({"PartitionKey": PARTITION, "RowKey": LIBRARY, "project": project, "doc": canonical({"since": self.clock().isoformat(), "by": who})}, retry_total=0)
        except ResourceExistsError:
            return
        except AzureError:
            raise SegmentUncertain("segments_unavailable") from None

    def every(self, project):
        from azure.core.exceptions import AzureError
        try:
            rows = list(self.t.query_entities("PartitionKey eq @p and project eq @j and RowKey ge @a and RowKey lt @b",
                                              parameters={"p": PARTITION, "j": project, "a": "clip:", "b": "clip;"}))
        except AzureError:
            raise SegmentUncertain("segments_unavailable") from None
        return [json.loads(r["doc"]) for r in rows]

    def write(self, doc, etag, what, who):
        """The clip's new state and its event, in one transaction. False: someone else was first."""
        from azure.core import MatchConditions
        from azure.core.exceptions import AzureError, HttpResponseError
        doc = {**doc, "n": doc["n"] + 1}
        key = self.key(doc["quote"], doc["position"])

        def row(name, d):
            return {"PartitionKey": PARTITION, "RowKey": name, "project": doc["project"], "doc": canonical(d)}
        first = ("create", row(key, doc)) if etag is None else \
            ("update", row(key, doc), {"mode": "replace", "etag": etag, "match_condition": MatchConditions.IfNotModified})
        event = {"what": what, "at": self.clock().isoformat(), "by": who, "sha256": doc["sha256"], "n": doc["n"]}
        try:
            self.t.submit_transaction([first, ("create", row(f"event:{doc['quote']}:{doc['position']:03d}:{doc['n']:04d}", event))], retry_total=0)
            return True
        except HttpResponseError as exc:
            if getattr(exc, "status_code", None) in (409, 412):
                return False
            raise SegmentUncertain("segments_unavailable") from None
        except AzureError:
            raise SegmentUncertain("segments_unavailable") from None

    def put(self, project, owner, quote_id, position, clip, *, looked=None):
        """Into the bin. The same request again changes nothing. ``looked``: (record, ETag) from before the question who uses the
        clip. If an approval, or anything else, changed the row since, nothing is written."""
        doc, etag = looked if looked is not None else self.read(quote_id, position)[:2]
        _need(doc is None or doc["state"] not in (DELETING, DELETED), "segment_gone")
        if doc is not None and doc["state"] == BINNED:
            return doc
        self.activate(project, owner)
        now = self.clock()
        new = {"project": project, "owner": owner, "quote": quote_id, "position": position, "bindId": clip["bindId"], "key": clip["blobKey"], "etag": clip["blobEtag"],
               "size": clip["sizeBytes"], "sha256": clip["sha256"], "state": BINNED, "binnedAt": now.isoformat(),
               "deletedAt": None, "plans": doc.get("plans", {}) if doc else {}, "n": doc["n"] if doc else 0}
        if not self.write(new, etag, "binned", owner):
            raise SegmentUncertain("segments_busy")
        return new

    def reserve(self, project, owner, slot, plan, until):
        """``plan`` is about to be approved with this clip. Refused when the clip is in the bin, or was."""
        for _ in range(4):
            doc, etag, _ = self.read(slot.quote_id, slot.position)
            _need(doc is None or doc["state"] not in OUT, "segment_in_bin")
            if doc is not None and doc.get("plans", {}).get(plan) == until:
                return
            base = doc or {"project": project, "owner": owner, "quote": slot.quote_id, "position": slot.position, "bindId": slot.bind_id, "etag": slot.blob_etag, "size": slot.size_bytes, "sha256": slot.sha256,
                           "key": f"long-videos/{project}/{slot.quote_id}/shots/{slot.position:03d}/{slot.bind_id}.mp4", "state": USED, "binnedAt": None, "deletedAt": None, "n": 0}
            if self.write({**base, "plans": {**base.get("plans", {}), plan: until}}, etag, "reserved", owner):          # none is forgotten: only the ledger ends a hold. A row has room for about 400; then the table refuses, and so does this
                return
        raise SegmentUncertain("segments_busy")

    def back(self, project, owner, quote_id, position, *, what="back"):
        doc, etag, _ = self.read(quote_id, position)
        _need(doc is not None and doc["project"] == project and doc["state"] != USED, "segment_not_in_bin")
        _need(doc["state"] not in (DELETING, DELETED), "segment_gone")
        if doc["state"] == BACK:
            return doc
        new = {**doc, "state": BACK, "binnedAt": None}
        if not self.write(new, etag, what, owner):
            raise SegmentUncertain("segments_busy")
        return new


# ------------------------------------------------------------------------------- who uses a clip
def over(until, now):
    """The plan's price has ended so long ago that nothing of it may still be expected."""
    return now >= datetime.fromisoformat(until) + ON_ITS_WAY


def settle(client, plans, now):
    """Each plan that holds the clip and that the ledger does not know: once its price has ended, the ledger writes for good that it is
    closed, and refuses an approval that arrives later because of that row. That is the proof; how long ago it was is none. A plan that
    was approved in the meantime is not touched: the ledger decides both in one step, and ``uses`` then finds the approval."""
    from ledger_studio import StudioHeld, close_if_never_approved
    for q, until in sorted((plans or {}).items()):
        if over(until, now) and _ledger(client, "approval", {"key": "approval:" + q}) is None:
            try:
                close_if_never_approved(client, q)
            except StudioHeld:
                raise SegmentUncertain("segments_unavailable") from None


def uses(table, client, project, owner, quote_id, position, clip, now, env, plans=None, *, asked=False):
    """([{quote_id, finished_at}] of the finished videos that use this clip, True if an approved plan still needs it).

    Every stored quote of the project is looked at, not a page of them. One that cannot be read ends the question: then
    nobody knows who uses the clip. A quote that was never approved does not count; an approval of it later is refused
    while the clip is in the bin (``without_binned``). ``plans``: {plan: last moment of its approval} from the clip's own row.
    Such a plan counts as needing the clip while the ledger does not know it. ``asked``: only the question before the bin; a plan
    whose price has ended does not count then, because the bin itself has it closed first (``settle``)."""
    from azure.core.exceptions import AzureError
    from long_video_reservations import PARTITION as QUOTES
    plans = plans or {}
    pinned = {quote_id, *plans}
    try:
        rows = list(table.query_entities(f"PartitionKey eq '{QUOTES}' and RowKey ge 'long-quote:' and RowKey lt 'long-quote;'"))
    except AzureError:
        raise SegmentUncertain("segments_unavailable") from None
    for row in rows:
        if not str(row.get("RowKey", "")).startswith("long-quote:") or row.get("projectId") != project:
            continue
        try:
            film = json.loads("".join(row[f"plan{i}"] for i in range(row["planChunks"]))).get("film")
            slots = [s for s in film["slots"] if type(s) is dict] if film is not None else []
            if any((s["quote_id"], s["position"]) == (quote_id, position) for s in slots):
                _need(all(s["bind_id"] == clip["bindId"] for s in slots if (s["quote_id"], s["position"]) == (quote_id, position)), "segment_unproven")
                pinned.add(row["RowKey"].partition(":")[2])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise SegmentUncertain("segments_unavailable") from None
    from ledger_builds import PUBLISH_WINDOW
    from ledger_studio import legacy_receipt
    done, needed = [], False
    for q in sorted(pinned):
        final = _ledger(client, "final", {"approval_id": q})
        if final is not None:
            done.append({"quote_id": q, "finished_at": final["committedAt"]})
            continue
        a = _ledger(client, "approval", {"key": "approval:" + q})
        if a is None:                                            # never approved; or its approval is on its way at this moment
            needed = needed or (q in plans and not (asked and over(plans[q], now)))
            continue
        if a.get("state") == "cancelled":
            continue
        closed = a.get("closedAt")
        if legacy_receipt(env, project, q) is not None:          # finished before 5.3: its receipt is not in the ledger
            done.append({"quote_id": q, "finished_at": closed})
            continue
        # a plan whose every clip is saved is joined for 14 days at most; after that nobody will
        needed = needed or not (a.get("state") in ("complete", "reconciled") and closed and now - datetime.fromisoformat(closed) > PUBLISH_WINDOW)
    return done, needed


def confirmation(clip, used_by):
    """What the owner agrees to: this exact file, and the videos that can then no longer be made again with it."""
    return sha256(canonical({"schema": "segment-bin-v1", "key": clip["blobKey"], "sha256": clip["sha256"], "used_by": [u["quote_id"] for u in used_by]}).encode()).hexdigest()


class _WithoutBinned:
    """The private videos, in which a clip in the bin is not there. Only for plans that are still to be approved."""

    def __init__(self, container, binned):
        self._container, self._binned = container, binned

    def __getattr__(self, name):
        return getattr(self._container, name)

    def get_blob_client(self, name):
        found = CLIP.fullmatch(name)
        if found and self._binned(found["project"], found["quote"], int(found["position"])):
            return _NotThere()
        return self._container.get_blob_client(name)


class _NotThere:
    def get_blob_properties(self, **_):
        from azure.core.exceptions import ResourceNotFoundError
        raise ResourceNotFoundError("in the bin")

    download_blob = get_blob_properties


def without_binned(container, env, table):
    """For a redo and for the approval of one: a clip in the bin is refused as any missing clip is, before anything is paid.
    ``table``: a function, called only when a saved clip is looked at."""

    def binned(project, quote_id, position):
        from azure.core.exceptions import ServiceRequestError
        try:
            if not marks_count(env, table, project):
                return False
            doc = Bin(table()).read(quote_id, position)[0]
        except SegmentUncertain:
            raise ServiceRequestError("segments_unavailable") from None     # the callers already answer 503 to this
        return doc is not None and doc["state"] in OUT
    return _WithoutBinned(container, binned)


def reserve(env, table, quote):
    """Right before ``quote`` is sent for approval: every saved clip that it uses is held for it, each in the clip's own row. From
    then on the clip cannot go into the bin until this plan is over, or can no longer be approved. StudioHeld, in the words that a
    missing clip has: nothing was asked for. While no clip was ever in the bin: two rows are read, nothing is written.
    ``table``: a function."""
    slots = {(s.quote_id, s.position): s for s in quote.film_slots if s.shot is None}
    if not slots:
        return
    from ledger_studio import StudioHeld
    try:
        if not marks_count(env, table, quote.project_id):
            return
        rows = Bin(table())
        for slot in slots.values():
            rows.reserve(quote.project_id, quote.owner_id, slot, quote.quote_id, quote.expires_at.isoformat())
    except SegmentRefused:
        raise StudioHeld("redo_base_unavailable") from None
    except SegmentUncertain:
        raise StudioHeld("ledger_unavailable") from None


# ------------------------------------------------------------------------------- what the owner sees
def stored(container, project, quote_id=None):
    """Every clip file that is really there: {(quote, position): [{key, size, at}]}."""
    from azure.core.exceptions import AzureError
    out = {}
    try:
        for b in container.list_blobs(name_starts_with=f"long-videos/{project}/" + (f"{quote_id}/shots/" if quote_id else "")):
            found = CLIP.fullmatch(b["name"])
            if found:
                out.setdefault((found["quote"], int(found["position"])), []).append({"key": b["name"], "size": b["size"], "at": b["last_modified"], "etag": str(b["etag"] or "").strip('"')})
    except AzureError:
        raise SegmentUncertain("segments_unavailable") from None
    return out


def videos(container, client, binned, project, now):
    """One line for each approved build or saved clip's video, newest first. ``left_out``: how many older ones are not in it.
    ``ledger_cut``: the ledger named only its newest videos; older ones without a saved clip are missing here, and their number is not known."""
    files, marks = stored(container, project), {(d["quote"], d["position"]): d["state"] for d in binned.every(project)}
    doc = _ledger(client, "builds", {"project": project}) or {"builds": []}
    approved = {b["approvalId"]: b["approvedAt"] for b in doc["builds"] if b["approvedAt"]}
    out = {q: {"quote_id": q, "approved_at": approved.get(q), "clips": 0, "binned": 0, "bytes": 0, "newest_at": None} for q in approved.keys() | {q for q, _ in files}}
    for at, found in files.items():
        row, state = out[at[0]], marks.get(at)
        row["binned" if state in (BINNED, DELETING) else "clips"] += 1
        row["bytes"] += sum(f["size"] for f in found)
        newest = max(f["at"] for f in found).astimezone(timezone.utc).isoformat()
        row["newest_at"] = max(row["newest_at"] or newest, newest)
    rows = sorted(out.values(), key=lambda r: (r["approved_at"] or r["newest_at"] or "", r["quote_id"]), reverse=True)
    return {"project_id": project, "as_of": now.isoformat(), "bytes": sum(r["bytes"] for r in rows), "videos": rows[:MOST], "left_out": max(0, len(rows) - MOST), **({"ledger_cut": True} if len(doc["builds"]) >= BUILDS_PAGE else {})}


def one(client, binned, project, quote_id, position, seconds, there, shot=None, *, days=None):
    """One clip as the owner sees it, or None while there is nothing to see. ``there``: its files. ``shot``: the ledger's word."""
    blank = {"position": position, "duration_s": seconds, "size_bytes": None, "sha256": None, "saved_at": None, "until": None}
    r = receipt(client, project, quote_id, position)
    if r is None:
        if shot is None or shot["state"] != "final":
            return None
        # rendered and paid, but our check did not take it. Fal had a copy; whether it still has one was not asked
        bind = _ledger(client, "bind", {"item_key": f"item:{quote_id}:{position - 1:03d}"})
        ends = (datetime.fromisoformat(bind["acceptedAt"]) + timedelta(days=days)).isoformat() if bind is not None and days else None
        return {**blank, "state": "not_saved", "until": ends}
    doc, _, _ = binned.read(quote_id, position)
    row = {**blank, "size_bytes": r["sizeBytes"], "sha256": r["sha256"], "saved_at": r["committedAt"]}
    if doc is not None and doc["state"] in OUT:
        return {**row, "state": "binned" if doc["state"] == BINNED else "gone"}
    whole = any((f["key"], f["size"], f["etag"]) == (r["blobKey"], r["sizeBytes"], r["blobEtag"].strip('"')) for f in there)
    return {**row, "state": "saved" if whole else "missing"}
