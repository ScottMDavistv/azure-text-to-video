"""Release 5.4 part 2: versions of a finished video, their approval and their money (design sections 5 to 7).

A version is made from the original joined film, never from another version, and never touches Fal or the ledger.
One table partition holds everything, so each rule below is one conditional transaction:
- ``version:<id>``  settings, their digest, the exact film, state, and the receipt once it is made;
- ``origin:<id>``  written once with the version and never changed: whose it is, and exactly what it asks for;
- ``approval:<id>``  written once with the approval and never changed: the same, and the room it holds;
- ``budget:<project>``  spent today, reserved by open versions, bytes stored, and the owner's Stop (release 5.4.2);
- ``upload:<project>:<name>``  every kept upload, counted before it is written;
- ``installation``  written once: the one project (release 5.4.2);
- ``run:<id>:<n>``  every run of the finishing job, written before it does anything.

Money: spent today + everything reserved + the held-back part never passes the daily limit. Approval and its
reservation are one transaction. A run is spent before it starts, and its reservation is given up only when it has ended. While it
works it counts twice, never not at all; if it ends on another day, it is counted on that day too. A lost run stays
spent. At midnight UTC the spent amount starts at zero and open reservations stay. Stills count against their own
smaller daily limit as well. The price is part of the approval and is checked again, with its date, before each run.
Storage: an approval holds room for the output of every run it allows. A run that lost its lease keeps its whole
room for good, so a file it may still write is already counted, and it can never become the version's result.

One project: only the project of the ``installation`` row may have versions (release 5.4.2). That row is written once, before
anything is counted, and never changed, and only when no row of another project is there, so a changed setting can never begin a second budget
or leave the first one behind. Its budget row is the whole installation's, and its owner alone may stop and start the
finishing work and see its money.

Stop: every press of "Stop the services" writes the next stop number on the budget row. Every approval and every run is
conditional on that row, so none is committed after it. A run holds the number it was claimed under and looks at it at the
last moment before every paid request is sent and before every stored file, so a quick Start does not revive it. Messages are
left where they are: a start that Azure still makes reads them, puts them back for five minutes and ends. So neither
Stop nor Start can lose approved work, and Start is only the mark. A result whose files were all stored before the
Stop may still be written; that pays for nothing.

States: ``intent`` (15 minutes) then exactly one of ``approved`` or ``expired``; ``approved`` ends as ``ready`` or
``failed``. The API commits ``approved`` only on an unexpired intent whose message is already in the queue; the job
expires only an intent whose time is over. Both writes are conditional on the same row, so only one can win. An
approval is not even sent in the intent's last minute, a request lives for seconds, and the job needs the table's
own time on the approval row to show that it was stored before the intent's end.

No reader sees a version whose row disagrees with its origin row. A version row that no longer agrees with its
approval row is held: no run, no result, and nobody's money is touched,
because nothing in it can be trusted to say whose money it would be.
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
KINDS = frozenset({"film", "stills", "voice", "words", "one", "check"})      # "check" (5.5, R197): finished files are looked at again; "one" (5.5, R243): a finished voice-over's languages in one file
LOOKS = frozenset({"stills", "words"})        # previews and suggestions: they have a smaller daily limit of their own
QUIET = LOOKS | {"check"}                      # never stands in the way of a finished video, in the list or while one is made. A check
                                               # counts against the main limit: suggestions must not use up what lets a paid film be seen
INTENT_FOR = timedelta(minutes=15)
SURE = timedelta(seconds=60)                   # far longer than one table request can live
MAX_RUNS = {"film": 5, "stills": 2, "voice": 2, "words": 2, "one": 2, "check": 2}
RUN_SECONDS = 900                              # one run's fixed longest time; the deployment sets the same limit
LEASE = timedelta(seconds=RUN_SECONDS + 120)
MAX_OUTPUT = {"film": 400 * 1024 * 1024, "stills": 700 * 1024, "words": 900 * 1024, "check": 64 * 1024}          # stills travel inside one answer
MAX_ONE = 500 * 1024 * 1024                    # the one file must also pass the download's own limit
JOB_DISK = 7 * 1024 * 1024 * 1024              # of the 8 GiB that Azure gives a job with 2 CPU
SPARE_DISK = 64 * 1024 * 1024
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


_ACCOUNT = r"/subscriptions/[0-9a-f-]{36}/resourceGroups/[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.CognitiveServices/accounts/[A-Za-z0-9-]{2,64}"
_SKU = r"[A-Z][0-9]{1,2}/[a-z0-9]{2,30}"                      # SKU/region
_RATES = {"speech": "STUDIO_SPEECH_MICRO_PER_MILLION", "translate": "STUDIO_TRANSLATOR_MICRO_PER_MILLION",
          "model_in": "STUDIO_MODEL_IN_MICRO_PER_MILLION", "model_out": "STUDIO_MODEL_OUT_MICRO_PER_MILLION"}
# 5.5 (R256): this price is also the switch of the high-definition voices. Without it every rate, digest and price is the
# one of 5.4.4. With it the services' digest is another one, so it is set only while nothing is open.
_HD_RATE = {"speech_hd": "STUDIO_SPEECH_HD_MICRO_PER_MILLION"}


# 5.4 part 3: which services, models and prices an approval is for. The API and the job have the same values; their
# digest is part of every approval that pays for one of them, so another service, version or price is another approval.
SERVICES = {
    "STUDIO_SPEECH_URL": r"https://[a-z0-9-]{2,64}\.cognitiveservices\.azure\.com/(?:tts/)?cognitiveservices/v1",
    "STUDIO_SPEECH_RESOURCE": _ACCOUNT, "STUDIO_SPEECH_SKU": _SKU,
    "STUDIO_TRANSLATOR_HOST": r"https://[a-z0-9-]{2,64}\.cognitiveservices\.azure\.com", "STUDIO_TRANSLATOR_RESOURCE": _ACCOUNT, "STUDIO_TRANSLATOR_SKU": _SKU,
    "STUDIO_MODEL_HOST": r"https://[a-z0-9-]{2,64}\.(?:cognitiveservices|openai)\.azure\.com", "STUDIO_MODEL_RESOURCE": _ACCOUNT, "STUDIO_MODEL_SKU": _SKU,
    "STUDIO_MODEL_NAME": r"[A-Za-z0-9._-]{1,64}", "STUDIO_MODEL_VERSION": r"[A-Za-z0-9._-]{1,64}/[A-Za-z0-9._-]{1,32}/[A-Za-z]{1,40}"}      # deployment; model/version/SKU


def services(env):
    """{setting: value} when every one is there and well formed, or None."""
    out = {name: env.get(name, "") for name in SERVICES}
    return out if all(re.fullmatch(SERVICES[n], v) for n, v in out.items()) else None


def output_room(kind, base, settings):
    """The most one run may store. A voice-over copies the picture, so its size is known; a logo encodes it again."""
    if kind == "one":
        return one_file_room(kind, base, settings)
    if kind != "voice":
        return MAX_OUTPUT[kind]
    picture = MAX_OUTPUT["film"] if settings.get("logo") else base["size_bytes"]
    return len(settings["voice"]["languages"]) * picture + _sounds(base, settings["voice"]["languages"]) + one_file_room(kind, base, settings)


def sentence_room(base, settings):
    """5.5 (R242): the most that the kept sentences of a voice-over can take, for all its runs together: twice the film's length
    of raw sound for each language. What is longer can never fit the film, and ends the version."""
    if settings.get("words"):                                 # a language task's own answers, each at most as large as its result
        return 2 * MAX_OUTPUT["words"]
    spoken = settings.get("voice")
    return len(spoken["languages"]) * (2 * base["seconds"] * 48_000 * 2 + 1024 * 1024) if spoken else 0


KEPT = ("voice", "words")                       # every paid answer of these is kept, so a run that starts again does not pay for it again


def whole_room(kind, base, settings, keep):
    """What an approval holds: every run's output and, switched on, the kept sentences once."""
    return MAX_RUNS[kind] * output_room(kind, base, settings) + (sentence_room(base, settings) if keep and kind in KEPT else 0)


def keeps(version):
    """True: this version's approval holds the room, so its finished sentences are kept. One from before, or switched off: no."""
    args = version["kind"], version["base"], version["settings"]
    return version["kind"] in KEPT and version["heldBytes"] >= whole_room(*args, True)


def _sounds(base, languages):
    return len(languages) * (base["seconds"] * 20_000 + 2 * 1024 * 1024)


def one_file_room(kind, base, settings):
    """5.5: the most the one file can take: the picture once, and every language's sound and captions. 0: there is none."""
    if kind == "one":
        picture, languages = max(f["size_bytes"] for f in settings["one"]["files"]), settings["one"]["languages"]
    elif kind == "voice" and settings["voice"].get("together"):
        picture, languages = MAX_OUTPUT["film"] if settings.get("logo") else base["size_bytes"], settings["voice"]["languages"]
    else:
        return 0
    return picture + _sounds(base, languages)


def disk_needed(kind, base, settings):
    """The most one run has on its disk at one time."""
    room = output_room(kind, base, settings) + SPARE_DISK
    if kind in ("one", "check"):
        return room + sum(f["size_bytes"] for f in settings[kind]["files"]) + (256 * 1024 * 1024 if kind == "check" else 0)
    # a voice-over also needs its raw sound, the film with a logo, and one language's mix
    return base["size_bytes"] + room + (base["seconds"] * 48_000 * 8 + MAX_OUTPUT["film"] * bool(settings.get("logo")) if kind == "voice" else 0)


def one_file_fits(kind, base, settings):
    """5.5, before anything is paid: the one file passes the download's limit, and a run has the disk for it."""
    room = one_file_room(kind, base, settings)
    _need(room <= MAX_ONE, "one_file_too_large")
    _need(not room or disk_needed(kind, base, settings) <= JOB_DISK, "not_enough_disk")


class Limits:
    """From the deployment. A missing or odd value turns the whole feature off, never a limit."""

    def __init__(self, env):
        def whole(name, low, high):
            raw = env.get(name, "")
            _need(re.fullmatch(r"[0-9]{1,15}", raw) and low <= int(raw) <= high, "versions_off")
            return int(raw)
        named = env.get("STUDIO_FINISHING_PROJECT", "")
        self.project = named if _uuid(named) else None                # uploads are counted without it; versions need it
        self.daily = whole("STUDIO_FINISHING_DAILY_MICRO", 1, 100_000_000)
        self.version = whole("STUDIO_FINISHING_VERSION_MICRO", 1, 100_000_000)
        self.held_back = whole("STUDIO_FINISHING_HELD_BACK_MICRO", 0, 100_000_000)
        self.run = whole("STUDIO_FINISHING_RUN_MICRO", 1, 10_000_000)
        self.previews = whole("STUDIO_FINISHING_PREVIEW_MICRO", 1, 100_000_000)
        self.storage = whole("STUDIO_FINISHING_STORAGE_BYTES", 1, 10**14)
        # 5.4 part 3: millionths of a dollar for a million units. Without them only their own kinds are off
        self.rates = {}
        for unit, name in {**_RATES, **_HD_RATE}.items():
            raw = env.get(name, "")
            if re.fullmatch(r"[0-9]{1,12}", raw) and int(raw) > 0:
                self.rates[unit] = int(raw)
        self.keep = env.get("STUDIO_KEEP_SENTENCES") == "1"           # 5.5 (R242): a finished sentence is never paid for again
        named = services(env)
        priced = env.get("STUDIO_FINISHING_PRICES_READ", "")
        _need(re.fullmatch(r"\d{4}-\d{2}-\d{2}", priced), "versions_off")
        try:
            self.priced = datetime.fromisoformat(priced).replace(tzinfo=timezone.utc)
        except ValueError:
            raise VersionRefused("versions_off") from None
        self.services = sha256(canonical({"services": named, "rates": self.rates, "read": priced}).encode()).hexdigest() if named and set(_RATES) <= set(self.rates) else None

    def one_run(self, settings):
        """The full possible price of one run: its computing and every paid call it may make, each made once."""
        units = settings.get("units", {}) if type(settings) is dict else {}
        if units:
            _need(self.services is not None and set(units) <= set(self.rates), "services_off")
            _need(settings.get("services") == self.services, "services_changed")
        return self.run + sum(-(-n * self.rates[u] // 1_000_000) for u, n in units.items())

    def maximum(self, kind, settings):
        most = MAX_RUNS[kind] * self.one_run(settings)
        _need(most <= self.version, "version_too_expensive")
        return most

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


def film_key(project, quote_id):
    return f"long-videos/{project}/{quote_id}/final.mp4"


def _intact(version_id, doc):
    """The row agrees with itself: this version, this project's own film, and every setting."""
    try:
        return (doc["id"] == version_id and doc["digest"] == settings_digest(doc["kind"], doc["base"], doc["settings"])
                and doc["base"]["blob_key"] == film_key(doc["project"], doc["base"]["quote_id"]) and doc["maximum"] == MAX_RUNS[doc["kind"]] * doc["runPrice"])
    except (KeyError, TypeError):
        return False


def prefix(project, version_id):
    return f"film-versions/{project}/{version_id}/"


_APPROVED = ("id", "project", "owner", "kind", "digest", "maximum", "runPrice", "intentEndsAt")


def _origin(doc):
    return {k: doc[k] for k in _APPROVED}


def _approval(doc, room):
    return {**_origin(doc), "room": room}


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
        return self._read_stamped(key)[:2]

    def _read_stamped(self, key):
        """(document, ETag, the table service's own time of the row's last write)."""
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            row = self.t.get_entity(partition_key=PARTITION, row_key=key, retry_total=0)
        except ResourceNotFoundError:
            return None, None, None
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None
        return json.loads(row["doc"]), row.metadata["etag"], row.metadata.get("timestamp")

    @staticmethod
    def _by(stamp, end):
        """Proven to be stored by ``end``. No time, or one without a zone, proves nothing."""
        return isinstance(stamp, datetime) and stamp.tzinfo is not None and stamp <= datetime.fromisoformat(end)

    def _proved(self, version_id, doc):
        """The version row is exactly what was approved, by the row that was written once with the approval."""
        known, _, stamp = self._read_stamped("approval:" + version_id)
        if known is None or not self._original(version_id, doc) or not self._by(stamp, known["intentEndsAt"]):
            return False
        try:
            if doc["charging"]:                               # the day is the one on the run's own write-once row
                run = self._read(f"run:{version_id}:{doc['charging']:02d}")[0]
                if run is None or run["day"] != doc["runDay"]:
                    return False
            return (_approval(doc, known["room"]) == known and doc["heldBytes"] == known["room"] and 0 <= doc["runs"] <= MAX_RUNS[doc["kind"]]
                    and doc["charging"] in (0, doc["runs"]) and bool(doc["charging"]) == bool(doc["leaseEndsAt"]) == bool(doc["runDay"])
                    and doc["reserved"] == doc["maximum"] - (doc["runs"] - bool(doc["charging"])) * doc["runPrice"] and 0 <= doc["lostRuns"] <= doc["runs"])
        except (KeyError, TypeError, ValueError):
            return False

    def _original(self, version_id, doc):
        """The version row still asks for exactly what its write-once origin row says, for the same owner."""
        origin = self._read("origin:" + version_id)[0]
        try:
            return origin is not None and _origin(doc) == origin and _intact(version_id, doc)
        except (KeyError, TypeError):
            return False

    def _seen(self, version_id, doc, stamp, origin):
        """What any reader may see, or None: only a row that agrees with its origin, and files in its own place. A
        result that the table stored after its run's lease had ended was never that run's to give."""
        try:
            if doc is None or origin is None or _origin(doc) != origin or not _intact(version_id, doc) or (doc["state"] == READY) != (doc["receipt"] is not None) \
                    or not all(f["key"].startswith(prefix(doc["project"], version_id)) for f in (doc["receipt"] or {"files": []})["files"]):
                return None
        except (KeyError, TypeError, AttributeError):
            return None
        if doc["state"] == READY and not self._by(stamp, doc["publishBy"]):
            return {**doc, "state": FAILED, "reason": "published_too_late", "receipt": None, "notes": None}
        return doc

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
        """The project's row. Every change of money, storage, Stop or a run begins here, so the one-project rule is here too:
        once the installation is written, no other project's row is ever read for a change or begun."""
        _need(self.bound(project), "versions_off")
        doc, etag = self._read("budget:" + project)
        day = self.clock().date().isoformat()
        doc = {"project": project, "day": day, "spent": 0, "reserved": 0, "previewSpent": 0, "previewReserved": 0, "stored": 0,
               "runs": 0, "stoppedAt": None, "stops": 0, **(doc or {})}                     # a row of 5.4.0 keeps what it counted
        if doc["day"] < day:                                  # reservations and stored bytes stay
            doc = {**doc, "day": day, "spent": 0, "previewSpent": 0, "runs": 0}
        return doc, etag

    def get(self, version_id):
        _need(_uuid(version_id), "version_missing")
        doc, _, stamp = self._read_stamped("version:" + version_id)
        return None if doc is None else self._seen(version_id, doc, stamp, self._read("origin:" + version_id)[0])

    def about(self, version_id):
        """(what a waiting message is for, True if nobody waits for it): only for the job's order and its log. Nothing is
        decided by it; ``claim`` reads and proves everything itself."""
        try:
            doc = self._read("version:" + version_id)[0]
        except VersionUncertain:
            doc = None
        task = ((doc or {}).get("settings") or {}).get("words")
        kind = (doc or {}).get("kind")
        return (kind if kind in KINDS else "unknown"), type(task) is dict and task.get("task") == "describe"

    def owned(self, project, owner, version_id):
        """The version, or the same refusal for a missing one and for someone else's."""
        doc = self.get(version_id)
        _need(doc is not None and (doc["project"], doc["owner"]) == (project, owner), "version_missing")
        return doc

    def room_for(self, project, limits, kind, base, settings):
        """Said before anything is paid. ``approve`` decides it again, in the same transaction that holds the room."""
        _need(self._budget(project)[0]["stored"] + whole_room(kind, base, settings, limits.keep) <= limits.storage, "storage_full")

    def listed(self, project, owner):
        from azure.core.exceptions import AzureError
        try:
            rows, origins = (list(self.t.query_entities("PartitionKey eq @p and project eq @j and RowKey ge @a and RowKey lt @b",
                                                        parameters={"p": PARTITION, "j": project, "a": k + ":", "b": k + ";"})) for k in ("version", "origin"))
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None
        known = {r["RowKey"].partition(":")[2]: json.loads(r["doc"]) for r in origins}
        docs = [self._seen(v, json.loads(r["doc"]), r.metadata.get("timestamp"), known.get(v)) for r in rows for v in [r["RowKey"].partition(":")[2]]]
        docs = [d for d in docs if d is not None and (d["project"], d["owner"]) == (project, owner)]
        docs.sort(key=lambda d: (d["createdAt"], d["id"]), reverse=True)
        # suggestions and stills never push a finished video off the page
        kept = ([d for d in docs if d["kind"] not in QUIET][:PAGE // 2 + 40] + [d for d in docs if d["kind"] in QUIET])[:PAGE]
        return sorted(kept, key=lambda d: (d["createdAt"], d["id"]), reverse=True)

    def description(self, project, owner, video):
        """The IDs of every try to describe one finished video, oldest first: a row of its own, so no list and no page size
        decides whether another one may be paid."""
        doc, etag = self._read(f"described:{project}:{video}")
        _need(doc is None or (doc["project"], doc["owner"], doc["video"]) == (project, owner, video), "version_missing")
        return (doc["tries"] if doc else []), etag

    def money(self, project, limits):
        b, _ = self._budget(project)
        return {"spent_micro": b["spent"], "reserved_micro": b["reserved"], "daily_micro": limits.daily - limits.held_back,
                "preview_spent_micro": b["previewSpent"], "preview_reserved_micro": b["previewReserved"], "preview_daily_micro": limits.previews,
                "stored_bytes": b["stored"], "storage_bytes": limits.storage}

    # ------------------------------------------------------------------------------- the owner's Stop and Start
    def bound(self, project):
        """False: the installation is written and it is another project's."""
        doc, _ = self._read("installation")
        return doc is None or doc["project"] == project

    def anything_installed(self):
        """True unless the table itself shows that nothing but uploaded pictures was ever there."""
        from azure.core.exceptions import AzureError
        try:
            return any(r["RowKey"].partition(":")[0] not in ("installation", "budget", "upload") for r in self.t.query_entities(f"PartitionKey eq '{PARTITION}'"))
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None

    def installed(self, project, *, create=False):
        """True: ``project`` is the one project of this installation. The row is made once, before the first upload, approval or
        Stop is counted, and only one of several first requests can make it."""
        _need(_uuid(project), "versions_off")
        doc, _ = self._read("installation")
        if doc is None and create:
            from azure.core.exceptions import AzureError
            try:
                others = [r for r in self.t.query_entities(f"PartitionKey eq '{PARTITION}'") if r["project"] != project]
            except AzureError:
                raise VersionUncertain("versions_unavailable") from None
            _need(not others, "versions_off")                 # what is counted there must be moved by a person first
            self._commit(("installation", {"project": project}, None))
            doc, _ = self._read("installation")
        return doc is not None and doc["project"] == project

    def _press(self, project, change):
        _need(self.installed(project, create=True), "versions_off")
        for _ in range(8):
            b, etag = self._budget(project)
            new = change(b)
            if new is None or self._commit(("budget:" + project, new, etag)):
                return
        raise VersionUncertain("versions_busy")

    def stop(self, project):
        """Every press is a Stop of its own, with the next number. The time of the first one is kept."""
        now = self.clock().isoformat()
        self._press(project, lambda b: {**b, "stoppedAt": b["stoppedAt"] or now, "stops": b["stops"] + 1})

    def start(self, project):
        self._press(project, lambda b: {**b, "stoppedAt": None} if b["stoppedAt"] else None)

    def state(self, project):
        return self._budget(project)[0]

    def stopped_for(self, version):
        """This run was claimed before a Stop, even if Start followed."""
        b = self.state(version["project"])
        return b["stoppedAt"] is not None or b["stops"] != version["stops"]

    def open_work(self, project):
        """Every approved version: (those that a run holds now, those that wait)."""
        from azure.core.exceptions import AzureError
        try:
            rows = [json.loads(r["doc"]) for r in self.t.query_entities("PartitionKey eq @p and project eq @j and RowKey ge @a and RowKey lt @b",
                                                                        parameters={"p": PARTITION, "j": project, "a": "version:", "b": "version;"})]
        except AzureError:
            raise VersionUncertain("versions_unavailable") from None
        now, open_ = self.clock(), [d for d in rows if d["state"] == APPROVED]
        held = [d for d in open_ if d["leaseEndsAt"] and now < datetime.fromisoformat(d["leaseEndsAt"])]
        return held, [d for d in open_ if d not in held]

    # ------------------------------------------------------------------------------- the API's three steps
    def _open(self, doc, now):
        """An approval of it exists, or could still be made. An intent past its whole time is over for certain: the job takes
        no approval that the table stamped later."""
        return doc is not None and (doc["state"] == APPROVED or (doc["state"] == INTENT and now < datetime.fromisoformat(doc["intentEndsAt"])))

    def begin(self, version_id, *, project, owner, kind, base, settings, limits, before=None, tries=None):
        """Write the intent. The same ID with the same content gives the version as it is now.

        ``before``: when the price that the owner saw ends; a request that arrives later makes nothing, so its ID can be
        given up for good then. The intent ends then too, so nothing slow after it, like the queue, stretches that time. A film has one version in the making at a time, whichever page or browser asks.
        ``tries``: (those before it, their row's ETag, this one) for a description: its row and the intent are one write."""
        _need(_uuid(version_id) and kind in KINDS, "version_invalid")
        maximum, digest = limits.maximum(kind, settings), settings_digest(kind, base, settings)
        _need(limits.project == project and self.installed(project, create=True), "versions_off")      # before anything, a repeated request too
        for _ in range(8):
            if self._read("version:" + version_id)[0] is not None:
                have = self.owned(project, owner, version_id)
                _need((have["digest"], have["maximum"]) == (digest, maximum), "version_id_used")
                return have
            _need(not self.state(project)["stoppedAt"], "services_stopped")     # and no try of a description is used up
            more = []
            if kind not in QUIET:
                place = f"making:{project}:{base['quote_id']}"
                other, etag = self._read(place)
                _need(other is None or not self._open(self.get(other["id"]), self.clock()), "another_being_made")
                more.append((place, {"project": project, "id": version_id}, etag))
            if tries is not None:
                past, etag, this = tries
                more.append((f"described:{project}:{base['quote_id']}", {"project": project, "owner": owner, "video": base["quote_id"], "tries": [*past, this]}, etag))
            now = self.clock()                                # read last
            _need(before is None or now < before - SURE, "approval_too_late")
            doc = {"id": version_id, "project": project, "owner": owner, "kind": kind, "base": base, "settings": settings,
                   "digest": digest, "maximum": maximum, "runPrice": limits.one_run(settings), "state": INTENT, "reason": None,
                   "createdAt": now.isoformat(), "intentEndsAt": min(now + INTENT_FOR, before or now + INTENT_FOR).astimezone(timezone.utc).isoformat(), "approvedAt": None, "endedAt": None,
                   "reserved": 0, "heldBytes": 0, "runs": 0, "lostRuns": 0, "charging": 0, "runDay": None, "claim": 0, "leaseEndsAt": None, "publishBy": None, "receipt": None, "notes": None}
            if self._commit(("version:" + version_id, doc, None), ("origin:" + version_id, _origin(doc), None), *more):
                return doc
            if tries is not None:
                return None                                   # another request was first: its try counts
        raise VersionUncertain("versions_busy")

    def approve(self, version_id, limits):
        """After the message is in the queue: the approval and its reservation, in one transaction."""
        limits.current(self.clock())
        for _ in range(8):
            doc, etag = self._read("version:" + version_id)
            _need(doc is not None, "version_missing")
            _need(self._original(version_id, doc), "approval_not_proven")       # nothing is written about a changed row
            if doc["state"] != INTENT:
                _need(doc["state"] != EXPIRED, doc["reason"])
                return doc                                    # approved before; its answer was lost
            b, betag = self._budget(doc["project"])
            _need(limits.project == doc["project"] and self.installed(doc["project"]), "versions_off")
            _need(not b["stoppedAt"], "services_stopped")     # the intent stays, and so does its message
            room = whole_room(doc["kind"], doc["base"], doc["settings"], limits.keep)
            look = doc["maximum"] if doc["kind"] in LOOKS else 0
            no = ("price_changed" if doc["maximum"] != MAX_RUNS[doc["kind"]] * limits.one_run(doc["settings"]) or doc["maximum"] > limits.version or doc["runPrice"] != limits.one_run(doc["settings"]) else
                  "daily_limit_reached" if b["spent"] + b["reserved"] + doc["maximum"] + limits.held_back > limits.daily else
                  "preview_limit_reached" if look and b["previewSpent"] + b["previewReserved"] + look > limits.previews else
                  "storage_full" if b["stored"] + room > limits.storage else None)
            now = self.clock()                                # read last: nothing slow is left before the one conditional write
            _need(now < datetime.fromisoformat(doc["intentEndsAt"]) - SURE, "approval_too_late")
            if no:                                            # decided for good, so its message starts no more runs
                if self._commit(("version:" + version_id, {**doc, "state": EXPIRED, "endedAt": now.isoformat(), "reason": no}, etag)):
                    raise VersionRefused(no)
                continue
            new = {**doc, "state": APPROVED, "approvedAt": now.isoformat(), "reserved": doc["maximum"], "heldBytes": room}
            if self._commit(("budget:" + doc["project"], {**b, "reserved": b["reserved"] + doc["maximum"], "previewReserved": b["previewReserved"] + look,
                                                             "stored": b["stored"] + room}, betag),
                            ("version:" + version_id, new, etag), ("approval:" + version_id, _approval(doc, room), None)):
                return new
        raise VersionUncertain("versions_busy")

    def count_upload(self, project, name, size, limits):
        """Before an upload is written: its bytes are counted once, whatever happens to the write afterwards. Bound to the one
        project like everything else: the first upload of an installation writes that project down before it counts a byte, so
        no other project's bytes can ever be counted beside it, whatever arrives at the same time."""
        _need(limits.project in (None, project) and self.installed(project, create=True), "versions_off")
        for _ in range(8):
            b, betag = self._budget(project)
            if self._read(f"upload:{project}:{name}")[0] is not None:
                return
            _need(b["stored"] + size <= limits.storage, "storage_full")
            if self._commit(("budget:" + project, {**b, "stored": b["stored"] + size}, betag),
                            (f"upload:{project}:{name}", {"project": project, "size": size, "at": self.clock().isoformat()}, None)):
                return
        raise VersionUncertain("versions_busy")

    # ------------------------------------------------------------------------------- the finishing job
    def claim(self, version_id, limits, in_time=lambda: True):
        """What to do with a message: ("drop", None), ("later", seconds), ("close", (version, reason)),
        ("held", None), ("late", None) or ("work", version). ``in_time``: asked after everything was read, right before a run
        is counted; False: too little time is left, nothing was counted and the message is for another start. A run
        is recorded, and its price moved from reserved to spent, before anything is done for it. "close": no more
        runs, and nothing was charged now; the job looks what is stored and then writes ``failed``."""
        for _ in range(8):
            doc, etag = self._read("version:" + version_id)
            if doc is None:
                return "drop", None                           # a message is sent only after its row, so no row: not ours
            if doc["state"] in FINAL:
                return ("drop" if self.get(version_id) is not None else "held"), None
            if not self._original(version_id, doc):
                return "held", None
            now = self.clock()
            if doc["state"] == INTENT:
                if now < datetime.fromisoformat(doc["intentEndsAt"]):
                    return "later", max(1, int((datetime.fromisoformat(doc["intentEndsAt"]) - now).total_seconds()) + 1)
                if self._commit(("version:" + version_id, {**doc, "state": EXPIRED, "endedAt": now.isoformat(), "reason": "approval_too_late"}, etag)):
                    return "drop", None
                continue
            if not self._proved(version_id, doc):
                return "held", None
            if limits.project != doc["project"] or not self.installed(doc["project"]):
                return "held", None
            if self.state(doc["project"])["stoppedAt"]:
                return "later", 300
            if doc["leaseEndsAt"] and now < datetime.fromisoformat(doc["leaseEndsAt"]):
                return "later", max(1, int((datetime.fromisoformat(doc["leaseEndsAt"]) - now).total_seconds()) + 1)
            if doc["leaseEndsAt"]:                            # its run never said how it ended: its room stays counted
                b, betag = self._budget(doc["project"])
                money, mine = self._paid(doc, b)
                self._commit(("budget:" + doc["project"], {**b, **money}, betag), ("version:" + version_id, {**doc, **mine, "leaseEndsAt": None, "lostRuns": doc["lostRuns"] + 1, "claim": doc["claim"] + 1}, etag))
                continue
            if doc["runs"] >= MAX_RUNS[doc["kind"]] or doc["reserved"] < doc["runPrice"]:
                return "close", (doc, doc["reason"] or "stopped_too_often")
            try:
                if limits.one_run(doc["settings"]) != doc["runPrice"]:
                    return "close", (doc, "price_changed")
                limits.current(now)
            except VersionRefused as refused:
                return "close", (doc, str(refused))
            price = doc["runPrice"]
            look = price if doc["kind"] in LOOKS else 0
            b, betag = self._budget(doc["project"])
            if b["stoppedAt"]:
                continue
            now = self.clock()                                # read last; no run starts across midnight UTC
            tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), timezone.utc)
            if b["day"] != now.date().isoformat() or tomorrow - now <= SURE:
                return "later", max(1, int((tomorrow - now).total_seconds()) + 1) if tomorrow - now <= SURE else 1
            n = doc["runs"] + 1
            new = {**doc, "runs": n, "claim": doc["claim"] + 1, "leaseEndsAt": (now + LEASE).isoformat(), "charging": n, "runDay": b["day"], "stops": b["stops"]}
            run = {"project": doc["project"], "version": version_id, "n": n, "day": b["day"], "price": price}
            if not in_time():
                return "late", None
            if self._commit(("budget:" + doc["project"], {**b, "spent": b["spent"] + price, "previewSpent": b["previewSpent"] + look, "runs": b["runs"] + 1}, betag),
                            ("version:" + version_id, new, etag), (f"run:{version_id}:{n:02d}", run, None)):
                return "work", new
        return "later", 60

    @staticmethod
    def _paid(doc, b):
        """What the end of a run gives up and counts: ({budget changes}, {version changes}). The amount stayed reserved
        for as long as the run could work. If the day is no longer the one it was counted on, it is counted on this one
        as well, in the same transaction, so no day has work that it did not pay for."""
        if not doc["charging"]:
            return {}, {}
        price, again = doc["runPrice"], doc["runPrice"] * (b["day"] != doc["runDay"])
        look = doc["kind"] in LOOKS
        return ({"reserved": b["reserved"] - price, "previewReserved": b["previewReserved"] - price * look, "spent": b["spent"] + again,
                 "previewSpent": b["previewSpent"] + again * look}, {"charging": 0, "runDay": None, "reserved": doc["reserved"] - price})

    def _end(self, doc, etag, state, *, mine=None, reason=None, receipt=None, notes=None, used=None, in_time=lambda: True):
        """The one final write: state, receipt, and everything still reserved given back. ``in_time``: asked after every
        reading, right before the write; False: nothing is written, and the lease's end settles it as for a run that died."""
        b, betag = self._budget(doc["project"])
        money, mine_now = self._paid(doc, b)
        b, doc = {**b, **money}, {**doc, **mine_now}
        kept = doc["heldBytes"] if used is None else min(doc["heldBytes"], used + doc["lostRuns"] * (doc["heldBytes"] // MAX_RUNS[doc["kind"]]))
        look = doc["reserved"] if doc["kind"] in LOOKS else 0
        new = {**doc, "state": state, "reason": reason, "receipt": receipt, "notes": notes, "endedAt": self.clock().isoformat(),
               "reserved": 0, "heldBytes": kept, "leaseEndsAt": None, "publishBy": doc["leaseEndsAt"]}
        if mine is not None and not self._holds(doc, mine, SURE):     # read last, with a minute to spare
            return None
        if not in_time():
            return None
        return self._commit(("budget:" + doc["project"], {**b, "reserved": b["reserved"] - doc["reserved"],
                                                                "previewReserved": b["previewReserved"] - look, "stored": b["stored"] - doc["heldBytes"] + kept}, betag),
                            ("version:" + doc["id"], new, etag))

    def _holds(self, doc, mine, spare=timedelta(0)):
        return (doc is not None and doc["state"] == APPROVED and doc["claim"] == mine["claim"] and doc["leaseEndsAt"] is not None
                and self.clock() < datetime.fromisoformat(doc["leaseEndsAt"]) - spare)

    def still_mine(self, mine):
        """Asked before every stored file: this run holds the claim and its lease has not ended."""
        return self._holds(self._read("version:" + mine["id"])[0], mine)

    def close(self, seen, reason, *, used, in_time=lambda: True):
        """``failed`` with no run of its own: nobody holds the version and nothing is charged."""
        doc, etag = self._read("version:" + seen["id"])
        return (doc is not None and doc["state"] == APPROVED and doc["claim"] == seen["claim"] and doc["leaseEndsAt"] is None
                and self._proved(seen["id"], doc) and self._end(doc, etag, FAILED, reason=reason, used=used, in_time=in_time))

    def finish(self, mine, state, **result):
        """Ready or failed, only by the run that holds the claim inside its lease. True: this is the version's result."""
        for _ in range(8):
            doc, etag = self._read("version:" + mine["id"])
            if not self._holds(doc, mine) or not self._proved(mine["id"], doc):
                return False
            if (done := self._end(doc, etag, state, mine=mine, **result)) is not False:
                return done is True
        raise VersionUncertain("versions_busy")

    def give_back(self, mine, reason, *, uncertain=False, in_time=lambda: True):
        """This run stopped for a reason that may pass: the next delivery may start at once. ``uncertain``: a file of
        it may still arrive, so its whole room stays counted."""
        doc, etag = self._read("version:" + mine["id"])
        if self._holds(doc, mine) and self._proved(mine["id"], doc):
            b, betag = self._budget(doc["project"])
            money, now_mine = self._paid(doc, b)
            if in_time():
                self._commit(("budget:" + doc["project"], {**b, **money}, betag), ("version:" + mine["id"], {**doc, **now_mine, "leaseEndsAt": None, "reason": reason, "lostRuns": doc["lostRuns"] + uncertain}, etag))
