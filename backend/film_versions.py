"""Release 5.4 part 2: versions of a finished video, their approval and their money (design sections 5 to 7).

A version is made from the original joined film, never from another version, and never touches Fal or the ledger.
One table partition holds everything, so each rule below is one conditional transaction:
- ``version:<id>``  settings, their digest, the exact film, state, and the receipt once it is made;
- ``budget:<project>``  spent today, reserved by open versions, bytes stored;
- ``run:<id>:<n>``  every run of the finishing job, written before it does anything.

Money: spent today + everything reserved + the held-back part never passes the daily limit. Approval and its
reservation are one transaction. A run moves its price from reserved to spent before it starts; a lost run stays
spent. At midnight UTC the spent amount starts at zero and open reservations stay.

States: ``intent`` (15 minutes) then exactly one of ``approved`` or ``expired``; ``approved`` ends as ``ready`` or
``failed``. The API commits ``approved`` only on an unexpired intent whose message is already in the queue; the job
expires only an intent whose time is over. Both writes are conditional on the same row, so only one can win.
Amounts are whole millionths of a dollar. Nothing here logs settings, texts or addresses.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID

PARTITION = "film-versions-v1"
INTENT, APPROVED, EXPIRED, READY, FAILED = "intent", "approved", "expired", "ready", "failed"
FINAL = frozenset({EXPIRED, READY, FAILED})
KINDS = frozenset({"film", "stills"})
INTENT_FOR = timedelta(minutes=15)
MAX_RUNS = 5
RUN_SECONDS = 900                              # one run's fixed longest time; the deployment sets the same limit
LEASE = timedelta(seconds=RUN_SECONDS + 120)
MAX_OUTPUT = {"film": 400 * 1024 * 1024, "stills": 700 * 1024}          # stills travel inside one answer
MAX_DOC = 30_000                               # one table property holds 32K characters
PAGE = 200


CONTAINER = re.compile(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/[a-z0-9](?:[a-z0-9-]{1,61})[a-z0-9]")
QUEUE = re.compile(r"https://[a-z0-9]{3,24}\.queue\.core\.windows\.net/[a-z0-9](?:[a-z0-9-]{1,61})[a-z0-9]")


class VersionRefused(RuntimeError):
    """A fixed reason only."""


class VersionUncertain(RuntimeError):
    """The table's answer was lost or it is unavailable. Nothing may be concluded; read again."""


def _need(ok, reason):
    if not ok:
        raise VersionRefused(reason)


class Limits:
    """From the deployment. A missing or odd value turns the whole feature off, never a limit."""

    def __init__(self, env):
        def whole(name, low, high):
            raw = env.get(name, "")
            _need(re.fullmatch(r"[0-9]{1,15}", raw) and low <= int(raw) <= high, "versions_off")
            return int(raw)
        self.daily = whole("STUDIO_FINISHING_DAILY_MICRO", 1, 100_000_000)
        self.version = whole("STUDIO_FINISHING_VERSION_MICRO", 1, 100_000_000)
        self.held_back = whole("STUDIO_FINISHING_HELD_BACK_MICRO", 0, 100_000_000)
        self.run = whole("STUDIO_FINISHING_RUN_MICRO", 1, 10_000_000)
        self.storage = whole("STUDIO_FINISHING_STORAGE_BYTES", 1, 10**14)
        priced = env.get("STUDIO_FINISHING_PRICES_READ", "")
        _need(re.fullmatch(r"\d{4}-\d{2}-\d{2}", priced), "versions_off")
        try:
            self.priced = datetime.fromisoformat(priced).replace(tzinfo=timezone.utc)
        except ValueError:
            raise VersionRefused("versions_off") from None

    def maximum(self):
        return MAX_RUNS * self.run

    def current(self, now):
        """A price older than 30 days stops paid work."""
        _need(timedelta(0) <= now - self.priced <= timedelta(days=30), "price_too_old")


def open_table(env, credential):
    from azure.data.tables import TableServiceClient
    account, name = env.get("STUDIO_VERSIONS_TABLE_ACCOUNT", ""), env.get("STUDIO_VERSIONS_TABLE", "")
    _need(re.fullmatch(r"[a-z0-9]{3,24}", account) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,62}", name), "versions_off")
    return TableServiceClient(endpoint=f"https://{account}.table.core.windows.net", credential=credential, connection_timeout=5, read_timeout=10,
                              retry_total=0).get_table_client(name)


def canonical(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def settings_digest(kind, base, settings):
    """What the owner confirms: the kind, the exact film and every setting."""
    return sha256(canonical({"schema": "film-version-v1", "kind": kind, "base": base, "settings": settings}).encode()).hexdigest()


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


class Store:
    def __init__(self, table, *, clock=lambda: datetime.now(timezone.utc)):
        self.t, self.clock = table, clock

    # ------------------------------------------------------------------------------- rows
    def _read(self, key):
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            row = self.t.get_entity(partition_key=PARTITION, row_key=key, retry_total=0)
        except ResourceNotFoundError:
            return None, None
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None
        return json.loads(row["doc"]), row.metadata["etag"]

    def _row(self, key, doc):
        text = canonical(doc)
        _need(len(text) <= MAX_DOC, "settings_too_large")
        return {"PartitionKey": PARTITION, "RowKey": key, "doc": text, "project": doc["project"]}

    def _commit(self, *ops):
        """``ops``: (key, doc, etag or None to create). True: committed; False: someone else changed a row first."""
        from azure.core import MatchConditions
        from azure.core.exceptions import AzureError, HttpResponseError
        batch = [("create", self._row(k, d)) if etag is None else
                 ("update", self._row(k, d), {"mode": "replace", "etag": etag, "match_condition": MatchConditions.IfNotModified})
                 for k, d, etag in ops]
        try:
            self.t.submit_transaction(batch, retry_total=0)
            return True
        except HttpResponseError as exc:
            if getattr(exc, "status_code", None) in (409, 412):
                return False
            raise VersionUncertain("versions_unavailable") from None
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None

    def _budget(self, project):
        doc, etag = self._read("budget:" + project)
        day = self.clock().date().isoformat()
        doc = doc or {"project": project, "day": day, "spent": 0, "reserved": 0, "stored": 0}
        if doc["day"] < day:                                  # reservations and stored bytes stay
            doc = {**doc, "day": day, "spent": 0}
        return doc, etag

    def get(self, version_id):
        _need(_uuid(version_id), "version_missing")
        doc, _ = self._read("version:" + version_id)
        return doc

    def owned(self, project, owner, version_id):
        """The version, or the same refusal for a missing one and for someone else's."""
        doc = self.get(version_id)
        _need(doc is not None and (doc["project"], doc["owner"]) == (project, owner), "version_missing")
        return doc

    def listed(self, project, owner):
        from azure.core.exceptions import AzureError
        try:
            rows = list(self.t.query_entities("PartitionKey eq @p and project eq @j and RowKey ge 'version:' and RowKey lt 'version;'",
                                              parameters={"p": PARTITION, "j": project}))
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None
        docs = [json.loads(r["doc"]) for r in rows if r["RowKey"].startswith("version:") and r["project"] == project]
        docs = [d for d in docs if d["owner"] == owner]
        docs.sort(key=lambda d: (d["createdAt"], d["id"]), reverse=True)
        return docs[:PAGE]

    def money(self, project, limits):
        b, _ = self._budget(project)
        return {"spent_micro": b["spent"], "reserved_micro": b["reserved"], "daily_micro": limits.daily - limits.held_back,
                "stored_bytes": b["stored"], "storage_bytes": limits.storage}

    # ------------------------------------------------------------------------------- the API's three steps
    def begin(self, version_id, *, project, owner, kind, base, settings, maximum):
        """Write the intent. The same ID with the same content gives the version as it is now."""
        _need(_uuid(version_id) and kind in KINDS, "version_invalid")
        now = self.clock()
        doc = {"id": version_id, "project": project, "owner": owner, "kind": kind, "base": base, "settings": settings,
               "digest": settings_digest(kind, base, settings), "maximum": maximum, "state": INTENT, "reason": None,
               "createdAt": now.isoformat(), "intentEndsAt": (now + INTENT_FOR).isoformat(), "approvedAt": None, "endedAt": None,
               "reserved": 0, "heldBytes": 0, "runs": 0, "claim": 0, "leaseEndsAt": None, "receipt": None, "notes": None}
        if self._commit(("version:" + version_id, doc, None)):
            return doc
        have = self.owned(project, owner, version_id)
        _need((have["digest"], have["maximum"]) == (doc["digest"], maximum), "version_id_used")
        return have

    def approve(self, version_id, limits):
        """After the message is in the queue: the approval and its reservation, in one transaction."""
        limits.current(self.clock())
        for _ in range(8):
            doc, etag = self._read("version:" + version_id)
            _need(doc is not None, "version_missing")
            if doc["state"] != INTENT:
                _need(doc["state"] != EXPIRED, doc["reason"])
                return doc                                    # approved before; its answer was lost
            now = self.clock()
            _need(now < datetime.fromisoformat(doc["intentEndsAt"]), "approval_too_late")
            b, betag = self._budget(doc["project"])
            room = MAX_OUTPUT[doc["kind"]]
            no = ("price_changed" if not doc["maximum"] == limits.maximum() <= limits.version else
                  "daily_limit_reached" if b["spent"] + b["reserved"] + doc["maximum"] + limits.held_back > limits.daily else
                  "storage_full" if b["stored"] + room > limits.storage else None)
            if no:                                            # decided for good, so its message starts no more runs
                if self._commit(("version:" + version_id, {**doc, "state": EXPIRED, "endedAt": now.isoformat(), "reason": no}, etag)):
                    raise VersionRefused(no)
                continue
            new = {**doc, "state": APPROVED, "approvedAt": now.isoformat(), "reserved": doc["maximum"], "heldBytes": room}
            if self._commit(("budget:" + doc["project"], {**b, "reserved": b["reserved"] + doc["maximum"], "stored": b["stored"] + room}, betag),
                            ("version:" + version_id, new, etag)):
                return new
        raise VersionUncertain("versions_busy")

    # ------------------------------------------------------------------------------- the finishing job
    def claim(self, version_id, limits):
        """What to do with a message: ("drop", None), ("later", seconds) or ("work"|"used up", version). A run is recorded, and its price
        moved from reserved to spent, before anything is done for it."""
        for _ in range(8):
            doc, etag = self._read("version:" + version_id)
            if doc is None or doc["state"] in FINAL:
                return "drop", None                           # a message is sent only after its row, so no row: not ours
            now = self.clock()
            if doc["state"] == INTENT:
                if now < datetime.fromisoformat(doc["intentEndsAt"]):
                    return "later", max(1, int((datetime.fromisoformat(doc["intentEndsAt"]) - now).total_seconds()) + 1)
                if self._commit(("version:" + version_id, {**doc, "state": EXPIRED, "endedAt": now.isoformat(), "reason": "approval_too_late"}, etag)):
                    return "drop", None
                continue
            if doc["leaseEndsAt"] and now < datetime.fromisoformat(doc["leaseEndsAt"]):
                return "later", max(1, int((datetime.fromisoformat(doc["leaseEndsAt"]) - now).total_seconds()) + 1)
            if doc["runs"] >= MAX_RUNS or doc["reserved"] < limits.run:
                return "used up", doc                         # the job looks what was stored, then writes ``failed``
            b, betag = self._budget(doc["project"])
            n = doc["runs"] + 1
            new = {**doc, "runs": n, "claim": doc["claim"] + 1, "leaseEndsAt": (now + LEASE).isoformat(), "reserved": doc["reserved"] - limits.run}
            run = {"project": doc["project"], "version": version_id, "n": n, "at": now.isoformat(), "price": limits.run}
            if self._commit(("budget:" + doc["project"], {**b, "reserved": b["reserved"] - limits.run, "spent": b["spent"] + limits.run}, betag),
                            ("version:" + version_id, new, etag), (f"run:{version_id}:{n:02d}", run, None)):
                return "work", new
        return "later", 60

    def _end(self, doc, etag, state, *, reason=None, receipt=None, notes=None, used=None):
        """The one final write: state, receipt, and everything still reserved given back."""
        b, betag = self._budget(doc["project"])
        kept = doc["heldBytes"] if used is None else used
        new = {**doc, "state": state, "reason": reason, "receipt": receipt, "notes": notes, "endedAt": self.clock().isoformat(),
               "reserved": 0, "heldBytes": kept, "leaseEndsAt": None}
        return self._commit(("budget:" + doc["project"], {**b, "reserved": b["reserved"] - doc["reserved"], "stored": b["stored"] - doc["heldBytes"] + kept}, betag),
                            ("version:" + doc["id"], new, etag))

    def finish(self, mine, state, **result):
        """Ready or failed, only by the run that still holds the claim. True: this run's result is the version's."""
        for _ in range(8):
            doc, etag = self._read("version:" + mine["id"])
            if doc is None or doc["state"] != APPROVED or doc["claim"] != mine["claim"]:
                return False
            if self._end(doc, etag, state, **result):
                return True
        raise VersionUncertain("versions_busy")

    def give_back(self, mine, reason):
        """This run stopped for a reason that may pass: the next delivery may start at once."""
        doc, etag = self._read("version:" + mine["id"])
        if doc is not None and doc["state"] == APPROVED and doc["claim"] == mine["claim"]:
            self._commit(("version:" + mine["id"], {**doc, "leaseEndsAt": None, "reason": reason}, etag))
