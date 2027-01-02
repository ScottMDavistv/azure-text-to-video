"""Release 5.5: content safety (R157, R194, R195, R199, R200, R257). ADMIN's policy of December 31, 2026.

Every decision belongs to the exact bytes it was made for (their SHA-256), one project, one kind and one policy version.
Only a complete answer of Azure for all four categories can pass. A missing, late, odd or unclear one is "unchecked": it
never passes, and it is no refusal either; the same thing can be checked again. Nothing here renders, speaks or approves.

Money: checks have a daily limit of their own. The most a check can cost is counted, in one conditional write, before
its first request, and it stays counted whatever becomes of the request. So an unclear one is never free and never lost.
There is one limit for the whole installation. What the check of a result can cost is set aside when the paid work is
approved, so finished work never waits for money; what was set aside counts on the day of the approval.
Each paid question has a row for its attempt, made before it is sent, and one for its outcome; neither is ever changed.
The first question of a check is asked alone; after that, up to ``AT_ONCE`` are under way together. The first failure stops every
question that was not sent yet, not those already under way; all of a group are counted before its first one is sent.

Evidence that comes later: a text, picture or sound can get a second answer after something already passed with the first one.
The same write that records it also names it in one list for the project ("again"). Each result knows what it was made from. So
a decision is joined with the new answer when it is read, and a finished file's result, or that of a file that copies it, no longer counts
until it was worked out again with everything that is on record.
No text, picture or address is logged or put into an error: only fingerprints, categories and levels. One text is stored, in the
same private table: what Azure heard in a sound, so that it is not paid for twice.

Off unless ``STUDIO_CONTENT_SAFETY=1``. A half or oddly configured check is not "off": then nothing passes.
"""
import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Event
from uuid import uuid4

PARTITION = "content-safety-v1"
POLICY = "2026-12-31.1"
# refused from this level on. Azure's four steps are 0, 2, 4 and 6. Only ADMIN changes these, and then POLICY changes too.
REFUSED_FROM = {"Sexual": 2, "Hate": 2, "SelfHarm": 2, "Violence": 4}
NEVER_OVERRIDDEN_FROM = {"Sexual": 4, "Hate": 6, "SelfHarm": 6, "Violence": 6}
CATEGORIES = tuple(REFUSED_FROM)
SHOWN = {"Sexual": "sexual", "Hate": "hate", "SelfHarm": "self_harm", "Violence": "violence"}
LEVELS = (0, 2, 4, 6)
API = "2024-09-01"
VIEWING, LOOKS = timedelta(minutes=20), 400                     # R259: one private look, and the parts a player may ask for
PIECE, OVERLAP = 1000, 100                                     # one billed record; Azure is surer about short texts
MAX_TEXT, MAX_IMAGE = 60_000, 4 * 1024 * 1024
MAX_ITEMS = 400
AT_ONCE = 8
HOST = re.compile(r"https://[a-z0-9-]{2,64}\.cognitiveservices\.azure\.com")
SHA = re.compile(r"[0-9a-f]{64}")
PASSED, REFUSED, UNCHECKED = "passed", "refused", "unchecked"


class SafetyRefused(Exception):
    """A fixed code and where: [{"field", "number", "category", "level"}]. Never the words themselves."""

    def __init__(self, code, where=(), *, gap=False):
        super().__init__(code)
        self.where, self.gap = list(where), gap                  # gap: beside the refusal, something could not be checked


class NoAnswer(Exception):
    """No usable answer. Nothing may be concluded."""


MOST_TRIES = 2                                                  # the first and one more; every one counts, whatever Azure answered (ADMIN, January 1, 2027)
GIVEN_UP = timedelta(minutes=10)                                # no call waits longer than a minute; an attempt without an outcome after this belongs to a run that died
PATIENCE = timedelta(minutes=30)                                # a part of a finished file gets its second attempt not sooner, so one outage cannot use up both
MOST_ADMITTED = 430                                             # different texts and pictures in one row: as many as a check reads, and a logo
MOST_AGAIN = 250                                                # parts of one project that ever got a second answer; one row names no more
FULL = "full"                                                   # stands for every part that the row could not name
MOST_WORDS = 20_000                                             # of one transcript, in characters: one row holds no more


def settings(env):
    """None: off, everything is as in 5.4.4. Otherwise the checked settings, or a refusal that stops new work."""
    if env.get("STUDIO_CONTENT_SAFETY", "") in ("", "0"):
        return None
    try:
        whole = {k: int(env[n]) for k, n in (("text", "STUDIO_SAFETY_TEXT_MICRO_PER_THOUSAND"), ("image", "STUDIO_SAFETY_IMAGE_MICRO_PER_THOUSAND"), ("daily", "STUDIO_SAFETY_DAILY_MICRO"), ("sound", "STUDIO_SAFETY_SOUND_MICRO_PER_HOUR"))
                 if re.fullmatch(r"[1-9][0-9]{0,8}", env.get(n, ""))}
        host, read = env.get("STUDIO_SAFETY_HOST", ""), datetime.fromisoformat(env["STUDIO_SAFETY_PRICES_READ"]).replace(tzinfo=timezone.utc)
        if env["STUDIO_CONTENT_SAFETY"] != "1" or len(whole) != 4 or since(env) in (None, EVER) or not HOST.fullmatch(host):
            raise ValueError
    except (KeyError, ValueError):
        raise SafetyRefused("safety_unavailable") from None
    return {**whole, "host": host, "read": read, "override": env.get("STUDIO_SAFETY_OVERRIDE") == "1"}


EVER = datetime(1970, 1, 1, tzinfo=timezone.utc)                  # stands for a date that cannot be read: then nothing is "from before"


def since(env):
    """When the check of finished videos began, or None: it was never installed. It is set once, with the first switch-on, and
    stays when the check is switched off again, so nothing that is held back is ever released by a switch. A damaged date, or
    none although the check is configured, releases nothing either (``EVER``)."""
    raw = env.get("STUDIO_SAFETY_SINCE", "")
    if not raw and env.get("STUDIO_CONTENT_SAFETY", "") in ("", "0"):
        return None
    try:
        at = datetime.fromisoformat(raw)
        return at if at.utcoffset() is not None else EVER
    except ValueError:
        return EVER


# ------------------------------------------------------------------------------- what Azure is asked and what it says
def pieces(text):
    """Parts of at most ``PIECE`` characters that together hold every character, each with the end of the one before, so
    nothing is missed because it stands on an edge."""
    if type(text) is not str or not text.strip() or len(text) > MAX_TEXT:
        raise SafetyRefused("safety_unavailable")
    out, at = [], 0
    while True:
        end = min(len(text), at + PIECE)
        if end < len(text) and (cut := text.rfind(" ", at + PIECE // 2, end)) > 0:
            end = cut
        out.append(text[at:end])
        if end == len(text):
            return out
        at = max(at + 1, end - OVERLAP)


def levels(raw):
    """{category: 0, 2, 4 or 6} from one answer, or NoAnswer: a category that is missing, doubled, unknown or has any other
    number proves nothing."""
    try:
        rows = json.loads(raw)["categoriesAnalysis"]
        found = {r["category"]: r["severity"] for r in rows}
        if len(rows) != len(CATEGORIES) or set(found) != set(CATEGORIES) or not all(type(v) is int and v in LEVELS for v in found.values()):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise NoAnswer from None
    return found


def judged(found):
    """(verdict, the worst offence as (category, level) or None). The worst is the highest level; sexual content first."""
    bad = sorted(((-v, CATEGORIES.index(c), c) for c, v in found.items() if v >= REFUSED_FROM[c]))
    return (REFUSED, (bad[0][2], -bad[0][0])) if bad else (PASSED, None)


def overridable(found):
    """ADMIN may release this one item (R259): refused, and nothing in it reaches a fixed limit."""
    return judged(found)[0] == REFUSED and all(v < NEVER_OVERRIDDEN_FROM[c] for c, v in found.items())


class Client:
    """Azure's two checks. ``post`` is ``finishing_services.post_once``: one try, no redirect, a fixed longest time."""

    def __init__(self, conf, token, post):
        self.conf, self.token, self.post = conf, token, post

    def _ask(self, what, body):
        try:
            status, data = self.post(f"{self.conf['host']}/contentsafety/{what}:analyze?api-version={API}", limit=64 * 1024, seconds=20, body=json.dumps(body, ensure_ascii=False).encode(),
                                     headers={"Authorization": f"Bearer {self.token()}", "Content-Type": "application/json", "User-Agent": "video-render-safety"})
        except Exception:                                       # its type or words could carry an address
            raise NoAnswer from None
        if status != 200:
            raise NoAnswer
        return levels(data)

    def text(self, piece):
        return self._ask("text", {"text": piece, "categories": list(CATEGORIES), "outputType": "FourSeverityLevels"})

    def image(self, data):
        return self._ask("image", {"image": {"content": base64.b64encode(data).decode()}, "categories": list(CATEGORIES), "outputType": "FourSeverityLevels"})


# ------------------------------------------------------------------------------- one thing to check
class Item:
    """``field``: a fixed word for where it stands; ``number``: the shot or line, or None. ``data``: a text or a picture's bytes.
    ``shrink``: gives a smaller copy of a picture that is too large for Azure. The decision always belongs to the original bytes."""

    def __init__(self, field, number, data, language=None, shrink=None):
        self.field, self.number, self.data, self.language = field, number, data, language
        self.kind = "text" if type(data) is str else "image"
        sent = data
        if self.kind == "image" and shrink is not None and type(data) is bytes and len(data) > MAX_IMAGE:
            sent = shrink(data)
        if self.kind == "image" and not (type(sent) is bytes and 0 < len(sent) <= MAX_IMAGE):       # nothing in this file opens a picture
            raise SafetyRefused("picture_too_large_to_check", [{"field": field, "number": number, "language": language, "category": None, "level": None}])
        self.sha = sha256(data.encode() if self.kind == "text" else data).hexdigest()
        self.parts = pieces(data) if self.kind == "text" else [sent]
        self.marks = [(self.kind, sha256(p.encode() if self.kind == "text" else p).hexdigest()) for p in self.parts]      # what exactly is sent

    def cost(self, conf, parts=None):
        return -(-(len(self.parts) if parts is None else parts) * conf[self.kind] // 1000)


def fresh(conf, now):
    """Before every paid request and before money is set aside: a price that was read within the last 30 days."""
    if not timedelta(0) <= now - conf["read"] <= timedelta(days=30):
        raise SafetyRefused("price_too_old")


def _said(reason):
    return type(reason) is str and 3 <= len(reason.strip()) <= 300 and reason.isprintable()


def _sound(found):
    return type(found) is dict and set(found) == set(CATEGORIES) and all(type(v) is int and v in LEVELS for v in found.values())


def _worst(findings):
    """{category: the highest level} of every finding, also of those that are too many to list."""
    return {c: max([f["level"] for f in findings if f["category"] == SHOWN[c]], default=0) for c in CATEGORIES}


def _mark(part):
    """One text, picture or sound, in one short word."""
    return f"{part[0]}:{part[1]}"


def final(verdict):
    return verdict.get("state") == PASSED or (verdict.get("state") == REFUSED and verdict.get("whole") is True)


class Store:
    """Decisions and the day's money, in the table of the finished-video versions, in a partition of their own."""

    def __init__(self, table, *, clock=lambda: datetime.now(timezone.utc)):
        self.t, self.clock = table, clock

    def _read(self, key):
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            row = self.t.get_entity(partition_key=PARTITION, row_key=key, retry_total=0)
        except ResourceNotFoundError as gone:
            if "TableNotFound" in f"{getattr(gone, 'error_code', '')} {gone}":
                raise SafetyRefused("safety_unavailable") from None      # no table is no proof that there is no row
            return None, None
        except AzureError:
            raise SafetyRefused("safety_unavailable") from None
        return json.loads(row["doc"]), row.metadata["etag"]

    def _write(self, key, doc, etag):
        """True, or False when somebody else was first."""
        return self._commit((key, doc, etag))

    def _commit(self, *writes):
        """All of them or none."""
        from azure.core import MatchConditions
        from azure.core.exceptions import AzureError, HttpResponseError
        ops = []
        for key, doc, etag in writes:
            row = {"PartitionKey": PARTITION, "RowKey": key, "project": doc["project"], "doc": json.dumps(doc, sort_keys=True, separators=(",", ":"))}
            ops.append(("create", row) if etag is None else ("update", row, {"mode": "replace", "etag": etag, "match_condition": MatchConditions.IfNotModified}))
        try:
            self.t.submit_transaction(ops, retry_total=0)
            return True
        except HttpResponseError as exc:
            if getattr(exc, "status_code", None) in (409, 412):
                return False
            raise SafetyRefused("safety_unavailable") from None
        except AzureError:
            raise SafetyRefused("safety_unavailable") from None

    @staticmethod
    def _key(project, item):
        return f"decision:{project}:{POLICY}:{item.kind}:{item.sha}"

    def known(self, project, item, again=None):
        """(levels, whole) of exactly this, or None. ``whole`` False: what was found so far, while a part is still unchecked.
        A row that does not agree with itself counts as none."""
        return self._decision(project, item.kind, item.sha, again)[0]

    def _decision(self, project, kind, sha, again=None):
        doc, etag = self._read(f"decision:{project}:{POLICY}:{kind}:{sha}")
        try:
            ok = doc is not None and (doc["project"], doc["policy"], doc["kind"], doc["sha256"]) == (project, POLICY, kind, sha) and _sound(doc["levels"]) and type(doc["whole"]) is bool and type(doc["marks"]) is list
        except (KeyError, TypeError):
            ok = False
        return ((self._joined(project, doc["levels"], doc["marks"], again), doc["whole"]) if ok else None), etag

    def _joined(self, project, found, marks, again=None):
        """``found`` with every answer that came later about one of ``marks``: the higher level of each category."""
        again = self.again(project)[0] if again is None else again
        for mark in marks if again else ():
            if mark in again or FULL in again:
                more = self.answer(project, tuple(mark.split(":")))[0]
                found = found if more is None else {c: max(found[c], more[c]) for c in CATEGORIES}
        return found

    def again(self, project):
        """({mark: how often something more was found out about it after an answer was there}, etag). Nearly always empty."""
        doc, etag = self._read(f"again:{project}:{POLICY}")
        if doc is not None and not (doc.get("project") == project and type(doc.get("marks")) is dict and all(type(n) is int for n in doc["marks"].values())):
            raise SafetyRefused("safety_unavailable")
        return (doc["marks"] if doc is not None else {}), etag

    def _named_again(self, project, marks):
        """The write that names ``marks`` in that list. A full list names no more; it counts under ``FULL`` instead, and then it stands for
        every part of the project: each finished file is open until it was worked out again, and each decision is joined with
        all its answers. That costs reads, never another paid question."""
        have, etag = self.again(project)
        new = {**have, **{m: have.get(m, 0) + 1 for m in marks}}
        if len(new) > MOST_AGAIN:
            new = {**have, **{m: have[m] + 1 for m in marks if m in have}, FULL: have.get(FULL, 0) + 1}
        return f"again:{project}:{POLICY}", {"project": project, "marks": new}, etag

    def _judge(self, project, items):
        """(the fingerprint of every decision, the list of ``again`` that was read before them and its etag), or a refusal that names what
        was refused or is open."""
        again, etag = self.again(project)
        refused, unchecked, rows = [], [], []
        for item in items:
            have = self.known(project, item, again)
            free = have is not None and have[1] and overridable(have[0]) and self.item_released(project, item.kind, item.sha, have[0])
            if have is not None and judged(have[0])[0] == REFUSED and not free:
                refused.append(_named(item, judged(have[0])[1]))
            elif have is None or not have[1]:
                unchecked.append(_named(item))
            else:
                rows.append(json.dumps([item.kind, item.sha, have[0], free], sort_keys=True))
        if refused or unchecked:
            raise SafetyRefused("content_refused" if refused else "content_unchecked", refused + unchecked, gap=bool(unchecked))
        return sha256("\n".join(sorted(rows)).encode()).hexdigest(), again, etag

    def admit(self, project, work, about, items, sends=()):
        """Right before paid work is approved: everything that goes into it, all of it at once, has passed or was released, by what is on
        record now and not when its check began. One row names the work, ``about`` (its own digest), every item, the fingerprint
        of their decisions and ``sends``, the digests of exactly what will be sent. That row and the unchanged list of ``again`` are one
        write, and whatever makes a decision stricter changes that list. So nothing stricter was on record at the moment of
        this write; if something was, it is read again, and refuses. ``still_admitted`` asks the same again before each paid request."""
        named = sorted({(i.kind, i.sha) for i in items})
        if not 0 < len(named) <= MOST_ADMITTED:
            raise SafetyRefused("safety_unavailable")
        for _ in range(8):
            mark, again, etag = self._judge(project, items)
            key = f"admitted:{POLICY}:{work}"
            doc = {"project": project, "work": work, "about": about, "items": [k[0] + s for k, s in named], "sha256": mark, "again": sum(again.values()), "sends": list(sends), "at": self.clock().isoformat()}
            if self._commit((key, doc, self._read(key)[1]), (f"again:{project}:{POLICY}", {"project": project, "marks": again}, etag)):
                return
        raise SafetyRefused("safety_unavailable")

    def still_admitted(self, *works, about=None, send=None):
        """The last look before one paid request. ``works``: every admission that belongs to it, judged together against one state of
        the list of ``again``. Without a row of ``admit`` for exactly each of them nothing is sent. Nothing found since any of them: nothing more is read.
        Otherwise every decision of all of them is read again between two equal readings of that list: a stricter one refuses, a
        mild one does not. Writes nothing and asks nobody. ``send``: the digest of what is about to be sent, where the approval named it."""
        try:
            docs = [self._read(f"admitted:{POLICY}:{work}")[0] for work in works]
            for doc, work in zip(docs, works, strict=True):
                if doc["work"] != work or (about is not None and doc["about"] != about) or (send is not None and send not in doc["sends"]) or not doc["items"]:
                    raise SafetyRefused("content_unchecked")
            (project,) = {doc["project"] for doc in docs}
            items = [Known({"t": "text", "i": "image"}[one[0]], one[1:]) for one in sorted({one for doc in docs for one in doc["items"]})]
            for _ in range(8):
                before = self.again(project)[0]
                if all(sum(before.values()) == doc["again"] for doc in docs):
                    return
                self._judge(project, items)
                if self.again(project)[0] == before:
                    return
        except (KeyError, TypeError, ValueError):                    # no row, one that does not agree with itself, or of two projects
            raise SafetyRefused("content_unchecked") from None
        raise SafetyRefused("safety_unavailable")

    def _levels(self, project, kind, sha):
        """The levels when every part was checked, else None."""
        have = self._decision(project, kind, sha)[0]
        return have[0] if have is not None and have[1] else None

    def keep(self, project, item, found, whole=True):
        """Joined with what is on record: the higher level of each category counts, whoever was first. So a finding is never
        lost to a part without an answer, and two answers that differ never give the milder one. Returns (levels, whole)."""
        for _ in range(8):
            have, etag = self._decision(project, item.kind, item.sha)
            if have is None and etag is not None:
                raise SafetyRefused("safety_unavailable")
            new = (found, whole) if have is None else ({c: max(found[c], have[0][c]) for c in CATEGORIES}, whole or have[1])
            marks = [_mark(m) for m in item.marks]
            doc = {"project": project, "policy": POLICY, "kind": item.kind, "sha256": item.sha, "levels": new[0], "whole": new[1], "marks": marks, "at": self.clock().isoformat()}
            worse = have is not None and have[1] and new[0] != have[0]       # something may already have passed with the milder one
            if new == have or self._commit((self._key(project, item), doc, etag), *([self._named_again(project, marks)] if worse else [])):
                return new
        raise SafetyRefused("safety_unavailable")

    # ---- money: one daily limit for the whole installation
    def _day(self):
        doc, etag = self._read("budget")
        day = self.clock().date().isoformat()
        return (doc if doc is not None and doc["day"] >= day else {"project": "installation", "day": day, "spent": 0}), etag

    def spend(self, project, micro, conf, aside=None, *, write=True):
        """Counts ``micro`` before anything is asked: first what was set aside under ``aside``, the rest for today. It is
        never given back, and an old price pays for nothing. ``write`` False: only whether it could be counted now."""
        for _ in range(8):
            fresh(conf, self.clock())
            kept, ketag = self._read("aside:" + aside) if aside else (None, None)
            have = kept["left"] if kept is not None and kept["project"] == project else 0
            rest, writes = micro - min(have, micro), []
            if have and micro:
                writes.append(("aside:" + aside, {**kept, "left": have - min(have, micro)}, ketag))
            if rest:
                doc, etag = self._day()
                if doc["spent"] + rest > conf["daily"]:
                    raise SafetyRefused("safety_limit_reached")
                writes.append(("budget", {**doc, "spent": doc["spent"] + rest}, etag))
            if not writes or not write or self._commit(*writes):
                return
        raise SafetyRefused("safety_unavailable")

    def set_aside(self, key, project, micro, conf, *, write=True):
        """Before paid work is approved: the most that checking its result can cost is counted today and kept for it. Pressed
        twice it counts once; if more is needed than was kept, the difference is added. ``write`` False: only whether it could be
        done now, for a price that is shown. It is never given back. True: this call set something aside."""
        for _ in range(8):
            have, etag = self._read("aside:" + key)
            if have is not None and have["project"] != project:
                raise SafetyRefused("safety_unavailable")
            more = micro - (have["micro"] if have is not None else 0)
            if more <= 0:
                return False
            fresh(conf, self.clock())
            doc, betag = self._day()
            if doc["spent"] + more > conf["daily"]:
                raise SafetyRefused("safety_limit_reached")
            kept = {"project": project, "micro": micro, "left": (have["left"] if have is not None else 0) + more, "day": doc["day"],
                    "at": self.clock().isoformat()}
            if not write or self._commit(("aside:" + key, kept, etag), ("budget", {**doc, "spent": doc["spent"] + more}, betag)):
                return write
        raise SafetyRefused("safety_unavailable")

    # ---- every paid question. Each attempt has a row of its own, created before it is sent, and so has its outcome. None is changed.
    @staticmethod
    def _row(what, project, part, n):
        return f"{what}:{project}:{POLICY}:{part[0]}:{part[1]}:{n}"

    def _asked(self, project, part, patience):
        """([every confirmed answer about exactly this], number of the attempt that may be made now or None). A second attempt needs
        the first one's outcome on record: unresolved. A run that died wrote none; after ``GIVEN_UP`` that is recorded for it.
        ``patience``: how long ago the failed one must be."""
        answers, sound = [], (lambda a: type(a) is str) if part[0] == "sound" else _sound
        for n in range(1, MOST_TRIES + 1):
            began, _ = self._read(self._row("attempt", project, part, n))
            if began is None:
                return answers, None if answers else n
            ended, _ = self._read(self._row("outcome", project, part, n))
            if ended is None:
                if self.clock() - datetime.fromisoformat(began["at"]) < GIVEN_UP:
                    return answers, None                         # somebody may be waiting for it at this moment
                if not self._write(self._row("outcome", project, part, n), {"project": project, "attempt": began["id"], "state": "unresolved", "why": "no outcome was written", "at": self.clock().isoformat()}, None):
                    return answers, None
                continue
            late = self._read(self._row("late", project, part, n))[0] if ended["state"] != "answered" else None
            for doc in (ended, late):
                if doc is not None and (doc["project"], doc["attempt"]) != (project, began["id"]):
                    raise SafetyRefused("safety_unavailable")
                if doc is not None and doc["state"] == "answered":
                    if not sound(doc["answer"]):
                        raise SafetyRefused("safety_unavailable")
                    answers.append(doc["answer"])
            if not answers and self.clock() - datetime.fromisoformat(ended["at"]) < patience:
                return answers, None
        return answers, None

    def answer(self, project, part, patience=timedelta(0)):
        """(what counts of everything that is on record, attempt that may be made now). Two answers that differ: the higher level of
        each category, and of a sound every version that was heard."""
        have, n = self._asked(project, part, patience)
        if not have:
            return None, n
        return (" ".join(sorted(set(have))) if part[0] == "sound" else {c: max(a[c] for a in have) for c in CATEGORIES}), None

    def _confirmed(self, key, doc):
        """Written, or found there word for word. Anything else is not proven."""
        try:
            if self._write(key, doc, None):
                return True
        except SafetyRefused:
            pass
        try:
            return self._read(key)[0] == doc
        except SafetyRefused:
            return False

    def _answered(self, key, project, part, doc):
        """The row of an answer, and in the same write how many answers there are about exactly this. From the second one on it is
        also named in the list of ``again``, so nothing that passed with the first one still counts. False: not proven."""
        count = f"answers:{project}:{POLICY}:{_mark(part)}"
        for _ in range(8):
            try:
                have, etag = self._read(count)
                n = have["n"] if have is not None else 0
                if self._commit((key, doc, None), (count, {"project": project, "n": n + 1}, etag), *([self._named_again(project, [_mark(part)])] if n else [])):
                    return True
                there = self._read(key)[0]
            except SafetyRefused:
                try:
                    return self._read(key)[0] == doc             # all of one write is there, or none of it
                except SafetyRefused:
                    return False
            if there is not None:
                return there == doc
        return False

    def ask(self, project, part, n, call, stop, item=None):
        """One attempt: its row, the call, its outcome, and then what the record says. None: not sent, or no answer on record. An answer
        whose row could not be confirmed counts as none. The first failure of any kind sets ``stop``, so nothing else is asked."""
        if stop.is_set():
            return None
        began = {"project": project, "id": uuid4().hex, "at": self.clock().isoformat()}
        try:
            if not self._write(self._row("attempt", project, part, n), began, None):
                return None                                      # another run has this attempt
        except SafetyRefused:
            stop.set()                                           # not known whether it is written: not sent, and it stays counted if it is
            return None
        try:
            got, why = call(), None
            if part[0] == "sound" and len(got) > MOST_WORDS:
                got, why = None, "more words than can be kept"
        except NoAnswer:
            got, why = None, "no answer that counts"
        ended = {"project": project, "attempt": began["id"], "at": self.clock().isoformat(), **({"state": "unresolved", "why": why} if why else {"state": "answered", "answer": got})}
        kept = self._confirmed(self._row("outcome", project, part, n), ended) if why else self._answered(self._row("outcome", project, part, n), project, part, ended)
        if not kept and not why:                                 # it was given up meanwhile: the answer still counts, and the finding first
            try:
                if item is not None:
                    self.keep(project, item, got, whole=False)
            except SafetyRefused:
                pass
            kept = self._answered(self._row("late", project, part, n), project, part, ended)
        if why or not kept:
            stop.set()
            return None
        try:
            return self.answer(project, part)[0]
        except SafetyRefused:
            stop.set()
            return None

    def keep_text(self, project, script, language, levels, checked, marks=()):
        """These exact words were checked whole: in the script's own language, in the language that is spoken and in English again.
        Written before they are spoken, with the levels that were really found, also when ADMIN had released one of them: a
        released text says nothing about the finished sound. ``checked``: the fingerprints of everything that was read; ``marks``:
        each part of it."""
        key = f"words:{project}:{POLICY}:{script}:{language}"
        for _ in range(8):
            have, etag = self._read(key)
            if have is not None:
                old = self.text_levels(project, script, language)
                if old is None:
                    raise SafetyRefused("safety_unavailable")
                levels = {c: max(levels[c], old[c]) for c in CATEGORIES}
                if levels == old and have["checked"] == checked:
                    return
            if self._write(key, {"project": project, "policy": POLICY, "sha256": script, "language": language, "levels": levels, "checked": checked, "marks": list(marks), "at": self.clock().isoformat()}, etag):
                return
        raise SafetyRefused("safety_unavailable")

    def text_levels(self, project, script, language, marks=None):
        """What those checks found, or None: they are not on record for exactly these words. ``marks``: a list that gets each part."""
        doc, _ = self._read(f"words:{project}:{POLICY}:{script}:{language}")
        try:
            ok = (doc["project"], doc["policy"], doc["sha256"], doc["language"]) == (project, POLICY, script, language) and _sound(doc["levels"]) and bool(SHA.fullmatch(doc["checked"])) and type(doc["marks"]) is list
        except (KeyError, TypeError):
            ok = False
        if ok and marks is not None:
            marks.extend(doc["marks"])
        return self._joined(project, doc["levels"], doc["marks"]) if ok else None

    def kept_date(self):
        """The date that was kept with the first use, or None: the check was never used here. This asks no setting."""
        doc, _ = self._read("cutover")
        return None if doc is None else since({"STUDIO_SAFETY_SINCE": str(doc.get("at")) or "x"})

    def cutover(self, at):
        """The date from which finished videos need a check, kept for good with the first use. The earlier one counts, so a
        setting that is changed later never releases anything."""
        if at == EVER:
            return at
        for _ in range(8):
            doc, etag = self._read("cutover")
            have = at if doc is None else since({"STUDIO_SAFETY_SINCE": str(doc.get("at")) or "x"})
            if doc is not None and have <= at:
                return have
            if self._write("cutover", {"project": "installation", "at": at.isoformat()}, etag):
                return at
        raise SafetyRefused("safety_unavailable")

    # ---- finished files: one row for the exact bytes of each MP4
    def verdict(self, project, sha):
        """{"state", "findings"} of exactly this file, or None: not looked at yet. A row that does not agree with itself is None.
        "unchecked" as well, when more was found out since about something it was made from, or about a file it copies."""
        doc, _ = self._read(f"file:{project}:{POLICY}:{sha}")
        try:
            if not ((doc["project"], doc["policy"], doc["sha256"]) == (project, POLICY, sha) and doc["state"] in (PASSED, REFUSED, UNCHECKED) and type(doc["findings"]) is list):
                return None
            return doc if doc["state"] == UNCHECKED or self._still(project, sha, doc) else {**doc, "state": UNCHECKED, "whole": False}
        except (KeyError, TypeError):
            return None

    def _still(self, project, sha, doc):
        """Does this result still hold everything that is on record about its parts?"""
        if doc["copies"]:                                        # a file of exact copies is never better than what it copies
            have = [self.verdict(project, one) for one in doc["copies"]]
            return all(v is not None and final(v) and (v["state"] == PASSED or (doc["state"] == REFUSED and all(v["worst"][c] <= doc["worst"][c] for c in CATEGORIES))) for v in have)
        again, _ = self.again(project)
        if not again:
            return True
        made, _ = self._read(f"made-from:{project}:{POLICY}:{sha}")
        if made is None or made["id"] != doc["id"]:
            return False
        return all(again.get(m, 0) <= doc["had"].get(m, 0) for m in (FULL, *made["marks"].split()))

    def keep_verdict(self, project, sha, state, findings=(), *, whole=True, worst=None, evidence=None, marks=(), had=None, copies=()):
        """What was refused once stays refused, whoever was first and also after a pass; the highest levels count. Passed is
        final otherwise, and refused when everything was checked. ``worst``: all four categories, over every part that was read;
        ``evidence``: how many parts that were and their fingerprint; each has a row of its own with its four levels. ``marks``: all
        of them, ``had``: how much of what came later about them is in this result; ``copies``: the files it holds copies of.
        A pass that no longer holds is replaced by the new result; a refusal stays one. Returns what counts."""
        key, worst = f"file:{project}:{POLICY}:{sha}", worst or _worst(findings)
        for _ in range(8):
            have, etag = self._read(key)
            holds = have is not None and final(have) and self._still(project, sha, have)
            if holds and (state != REFUSED or (have["state"] == REFUSED and all(worst[c] <= have["worst"][c] for c in CATEGORIES))):
                return have["state"]
            if have is not None and have.get("state") == REFUSED:
                state, findings, worst = REFUSED, findings or have["findings"], {c: max(worst[c], have["worst"][c]) for c in CATEGORIES}
                whole = whole or holds                           # with something open since, only the new look says whether all was read
            mine = uuid4().hex
            doc = {"project": project, "policy": POLICY, "sha256": sha, "id": mine, "state": state, "findings": list(findings)[:60], "worst": worst, "whole": whole, "evidence": evidence, "had": had or {}, "copies": list(copies), "at": self.clock().isoformat()}
            made = f"made-from:{project}:{POLICY}:{sha}"
            if self._commit((key, doc, etag), (made, {"project": project, "id": mine, "marks": " ".join(sorted(set(marks)))}, self._read(made)[1])):
                return state
        raise SafetyRefused("safety_unavailable")

    def _file_levels(self, project, sha):
        """The worst level of each category in a refused file that may be released, or None."""
        have = self.verdict(project, sha)
        if have is None or have["state"] != REFUSED:
            return None
        found = have.get("worst") if final(have) else None             # a part that could not be checked is never released
        return found if found is not None and overridable(found) else None

    def release(self, project, sha, *, who, reason):
        """R259: ADMIN lets go of exactly this file, once and for good on record. Only what was refused, and never above a
        fixed limit. Who may ask, and how fresh the sign-in is, is decided before this is called."""
        found = self._file_levels(project, sha)
        if found is None or not _said(reason):
            raise SafetyRefused("override_not_allowed")
        self._let_go(f"release:{project}:{POLICY}:{sha}", project, sha, found, who, reason)

    def copied(self, project, sha, parts):
        """The verdict of a file that holds only exact copies of ``parts``, each already checked; the job compared every copied
        track before it stored the file. Kept as the file's own: a release of a part is no release of it. False: a part has
        no final verdict yet."""
        have = [self.verdict(project, p) for p in parts]
        if not have or not all(v is not None and final(v) for v in have):
            return False
        bad = [v for v in have if v["state"] == REFUSED]
        worst = {c: max([v["worst"][c] for v in bad], default=0) for c in CATEGORIES}        # of every finding, also of those not listed
        mine = self.verdict(project, sha)
        if mine is None or mine["state"] == UNCHECKED or (bad and not (mine["state"] == REFUSED and all(worst[c] <= mine["worst"][c] for c in CATEGORIES))):
            self.keep_verdict(project, sha, REFUSED if bad else PASSED, [f for v in bad for f in v["findings"]], worst=worst, copies=parts,
                              evidence={"copies": len(parts), "sha256": sha256("\n".join(json.dumps([p, v["state"], v["worst"]], sort_keys=True) for p, v in zip(parts, have)).encode()).hexdigest()})
        return True

    def _let_go(self, key, project, sha, found, who, reason):
        doc = {"project": project, "policy": POLICY, "sha256": sha, "who": who, "reason": reason.strip(), "levels": found, "at": self.clock().isoformat()}
        if not self._write(key, doc, None) and not self._gone(key, project, sha, found):
            raise SafetyRefused("safety_unavailable")

    def _gone(self, key, project, sha, found):
        """It was released, and nothing worse was found since."""
        doc, _ = self._read(key)
        return doc is not None and (doc.get("project"), doc.get("policy"), doc.get("sha256")) == (project, POLICY, sha) and _sound(doc.get("levels")) and all(found[c] <= doc["levels"][c] for c in CATEGORIES)

    def released(self, project, sha):
        found = self._file_levels(project, sha)
        return found is not None and self._gone(f"release:{project}:{POLICY}:{sha}", project, sha, found)

    def release_item(self, project, kind, sha, *, who, reason):
        """The same for one text or picture before paid work, by the levels that are on record for exactly it."""
        found = self._levels(project, kind, sha)               # None as well while a part could not be checked
        if found is None or not overridable(found) or not _said(reason):
            raise SafetyRefused("override_not_allowed")
        self._let_go(f"allowed:{project}:{POLICY}:{kind}:{sha}", project, sha, found, who, reason)

    def item_released(self, project, kind, sha, found):
        return self._gone(f"allowed:{project}:{POLICY}:{kind}:{sha}", project, sha, found)

    def may_be_released(self, project, sha):
        """Refused, not released yet, and below every fixed limit."""
        return self._file_levels(project, sha) is not None and not self.released(project, sha)

    def use_sign_in(self, project, sign_in, purpose, *, who):
        """One new sign-in is for one text, one picture, or looking at and releasing one video. Pressed again for the same
        thing it still counts; for anything else it is used up."""
        key, doc = "sign-in:" + sha256(sign_in.encode()).hexdigest(), {"project": project, "purpose": purpose, "who": who}
        if not self._write(key, {**doc, "at": self.clock().isoformat()}, None):
            have, _ = self._read(key)
            if have is None or {k: have.get(k) for k in doc} != doc:
                raise SafetyRefused("sign_in_again")

    # ---- the private look at a file that is held back, before it may be released
    def begin_viewing(self, project, sha, *, who, quote, version, bearer):
        """``bearer``: the fingerprint of the one sign-in token that opens it. No other token sees the file or releases it."""
        if not self.may_be_released(project, sha):
            raise SafetyRefused("override_not_allowed")
        now, vid = self.clock(), str(uuid4())
        doc = {"project": project, "id": vid, "sha256": sha, "who": who, "bearer": bearer, "quote": quote, "version": version, "began": now.isoformat(),
               "ends": (now + VIEWING).isoformat(), "looks": [], "arrived": None, "used": None}
        if not self._write(f"viewing:{project}:{vid}", doc, None):
            raise SafetyRefused("safety_unavailable")
        return doc

    def _viewing(self, project, vid, who, bearer):
        doc, etag = self._read(f"viewing:{project}:{vid}")
        if doc is None or (doc["project"], doc["id"], doc["who"], doc["bearer"]) != (project, vid, who, bearer) or self.clock() >= datetime.fromisoformat(doc["ends"]) or doc["used"] is not None:
            raise SafetyRefused("viewing_over")
        return doc, etag

    def still_open(self, project, vid, *, who, bearer):
        """Asked again while the file is sent: it was not ended or used meanwhile."""
        self._viewing(project, vid, who, bearer)

    def look(self, project, vid, *, who, bearer):
        """One part of the file is asked for: recorded first, then sent."""
        for _ in range(8):
            doc, etag = self._viewing(project, vid, who, bearer)
            if len(doc["looks"]) >= LOOKS:
                raise SafetyRefused("viewing_over")
            if self._write(f"viewing:{project}:{vid}", {**doc, "looks": [*doc["looks"], self.clock().isoformat()]}, etag):
                return doc
        raise SafetyRefused("safety_unavailable")

    def arrived(self, project, vid, *, who, bearer):
        """The whole file, from its first to its last byte, was sent in one answer."""
        for _ in range(8):
            doc, etag = self._viewing(project, vid, who, bearer)
            if doc["arrived"] is not None or self._write(f"viewing:{project}:{vid}", {**doc, "arrived": self.clock().isoformat()}, etag):
                return

    def use_viewing(self, project, vid, *, who, bearer, sha, reason, looked):
        """The session is used up first, so that two presses can never release twice or something else. ``looked``: ADMIN's own
        word; without it, or before the whole file was sent, nothing is released."""
        doc, etag = self._viewing(project, vid, who, bearer)
        if doc["sha256"] != sha or doc["arrived"] is None or looked is not True or not _said(reason) or not self.may_be_released(project, sha):
            raise SafetyRefused("override_not_allowed")
        if not self._write(f"viewing:{project}:{vid}", {**doc, "used": self.clock().isoformat()}, etag):
            raise SafetyRefused("viewing_over")
        self.release(project, sha, who=who, reason=reason)

    def may_be_seen(self, project, shas, *, released=True):
        """Every one of these files has passed or was released; else a refusal that names the state. ``released`` False: for a
        file that has no verdict of its own, only a pass of the whole counts."""
        for sha in shas:
            have = self.verdict(project, sha)
            state = have["state"] if have else None
            if state != PASSED and not (state == REFUSED and released and self.released(project, sha)):
                raise SafetyRefused("content_held" if state == REFUSED else "content_not_checked")

    def picture_may_be_seen(self, project, sha):
        """One picture that was checked as an item of its own: whole and passed, or released by ADMIN."""
        have = self._decision(project, "image", sha)[0]
        if have is None or not have[1]:
            raise SafetyRefused("content_not_checked")
        if judged(have[0])[0] == REFUSED and not self.item_released(project, "image", sha, have[0]):
            raise SafetyRefused("content_held")

    def spent(self):
        return self._day()[0]["spent"]


def _named(item, offence=None, may=False):
    """``may``: ADMIN can release it, so its kind and fingerprint are named too. Both say nothing about the words."""
    return {**({"item": item.sha, "kind": item.kind} if may else {}), "field": item.field, "number": item.number, "language": item.language, "category": SHOWN[offence[0]] if offence else None, "level": offence[1] if offence else None}


def check(items, *, project, store, client, conf, ask=True, passed=(), releases=True, most=MAX_ITEMS, aside=None, levels_of=None, patience=timedelta(0)):
    """Every item has passed, or SafetyRefused names each one that has not: ``content_refused`` if any was refused, else
    ``content_unchecked``. ``ask`` False: only decisions that exist count, and nothing is asked or paid. ``passed``:
    [(script, language, its source)] that is on record as checked when, and only when, nothing here is refused or open.
    ``releases`` False: for finished files, where what ADMIN released before the work decides nothing. ``levels_of``: a dict that gets
    what is known of each item, its four levels and whether it was read whole, also when this refuses."""
    if not 0 < len(items) <= most:
        raise SafetyRefused("safety_unavailable")
    found, open_, again = {}, {}, store.again(project)[0]
    for item in items:
        key = (item.kind, item.sha)
        if key not in found and key not in open_:
            have = store.known(project, item, again)
            if have is not None:
                found[key] = have
            if have is None or not have[1]:
                open_[key] = item
    if open_ and ask:
        parts = {p: (item, data) for item in open_.values() for p, data in zip(item.marks, item.parts, strict=True)}
        known = {p: store.answer(project, p, patience) for p in parts}
        answers, todo, stop = {p: a for p, (a, _) in known.items() if a is not None}, [(p, n) for p, (a, n) in known.items() if n is not None], Event()
        if patience and any(a is None and n is None for a, n in known.values()):
            todo = []                                            # one part of this file cannot be asked now, so the file cannot pass now: nothing is paid for it

        def price(some):
            return sum(item.cost(conf, sum(p in some for p in item.marks)) for item in open_.values())
        store.spend(project, price({p for p, _ in todo}), conf, aside, write=False)         # all of it has to fit, or nothing is asked
        with ThreadPoolExecutor(AT_ONCE) as pool:
            groups = [todo[:1], *(todo[at:at + AT_ONCE] for at in range(1, len(todo), AT_ONCE))]           # one alone first: is Azure there?
            for now in groups if todo else ():
                if stop.is_set():                                # after the first failure the others keep both of their attempts
                    break
                store.spend(project, price({p for p, _ in now}), conf, aside)
                answers.update(zip((p for p, _ in now), pool.map(lambda pn: store.ask(project, pn[0], pn[1], lambda: getattr(client, parts[pn[0]][0].kind)(parts[pn[0]][1]), stop, parts[pn[0]][0]), now)))
        for key, item in open_.items():
            seen = [answers.get(p) for p in item.marks]
            some = [s for s in seen if s is not None]
            if some:
                found[key] = store.keep(project, item, {c: max(s[c] for s in some) for c in CATEGORIES}, len(some) == len(seen))
    for _ in range(8):                                           # what was found meanwhile, by whomever, counts here too
        now = store.again(project)[0]
        if now == again:
            break
        again = now
        for item in items:
            have = store.known(project, item, again)
            key = (item.kind, item.sha)
            if have is not None and key in found:
                found[key] = ({c: max(found[key][0][c], have[0][c]) for c in CATEGORIES}, have[1])
    else:
        raise SafetyRefused("safety_unavailable")
    if levels_of is not None:
        levels_of.update(found)
    refused, unchecked = [], []
    for item in items:
        have, whole = found.get((item.kind, item.sha), (None, False))
        bad = have is not None and judged(have)[0] == REFUSED
        if bad and not (whole and releases and overridable(have) and store.item_released(project, item.kind, item.sha, have)):
            refused.append(_named(item, judged(have)[1], whole and conf.get("override", False) and overridable(have)))
        elif not whole:
            unchecked.append(_named(item))
    if refused:                                                  # what could not be checked is named too, without a category
        raise SafetyRefused("content_refused", refused + unchecked, gap=bool(unchecked) or not all(found[(i.kind, i.sha)][1] for i in items if (i.kind, i.sha) in found))
    if unchecked:
        raise SafetyRefused("content_unchecked", unchecked)
    for script, language, source in passed:
        about = [i for i in items if i.language in (language, source)]
        store.keep_text(project, script, language, {c: max(found[(i.kind, i.sha)][0][c] for i in about) for c in CATEGORIES},
                        sha256("".join(i.sha for i in about).encode()).hexdigest(), sorted({_mark(m) for i in about for m in i.marks}))


# ------------------------------------------------------------------------------- what is checked before paid work
def quote_items(quote, picture, shrink=None):
    """Everything of a video plan that goes to Fal: the shared look, every new prompt, both together as the model reads
    them, and every picture's exact bytes. ``picture(reference)`` gives those bytes."""
    brief, out = (quote.shared_brief or "").strip(), []
    if brief:
        out.append(Item("look", None, brief))
    places = {slot.shot: n for n, slot in enumerate(quote.film_slots, 1) if slot.shot is not None}
    for n, shot in enumerate(quote.shots, 1):
        prompt, place = shot.prompt.strip(), places.get(n, n)
        out.append(Item("shot", place, prompt))
        if brief:
            out.append(Item("shot", place, brief + "\n\n" + prompt))         # as ``provider_text`` joins them
        out.extend(Item("picture", place, picture(r), shrink=shrink) for r in shot.references or ())
    return out


# Microsoft did not train and test its text check for these; they also need the translation back into English (ADMIN)
LESS_SURE = frozenset({"uk", "sv", "ar", "ko"})


def script_items(script, languages):
    """Every line of a voice-over in every language that will be spoken or shown as a caption."""
    return [Item("line", n, line["text"][c], c) for c in languages for n, line in enumerate(script["lines"], 1)]


def cost_of_result(conf, seconds, shots, *, films=1, scene=False):
    """The most that checking finished films of this length can cost: a picture for every second and both edges of every shot,
    the sound, and the text of what was heard. ``scene``: the original sound under a voice that nobody can hear again."""
    each = -(-conf["text"] // 1000)
    heard_ = -(-seconds * conf["sound"] // 3600) + (1 + seconds * SPEECH // (PIECE // 2)) * each
    return films * (min(seconds + 2 * shots, MOST_FRAMES) * -(-conf["image"] // 1000) + heard_) + (heard_ if scene else 0)


# ------------------------------------------------------------------------------- finished videos (R197, R198)
SPEECH = 30                                                     # characters a second: more than anybody speaks
# what Azure's sound recognition lists for its fast model. The others cannot be heard again, so their sound stays "could not
# be checked", unless the exact words that were spoken passed all three text checks (ADMIN, December 31, 2026)
HEARD = {"en": "en-US", "fr": "fr-FR", "de": "de-DE", "it": "it-IT", "ja": "ja-JP", "zh": "zh-CN", "ko": "ko-KR", "es": "es-ES"}
TRANSCRIBE = "2025-10-15"
BY_TEXT = frozenset({"uk", "sv", "ar"})
MOST_FRAMES = 240


NEAR = 1000                                                     # ms: as far as two lengths of the same sound may differ


def length_of(sound):
    """The milliseconds of sound in a FLAC file, from its own first block (STREAMINFO), or NoAnswer."""
    if len(sound) < 42 or sound[:4] != b"fLaC" or sound[4] & 0x7F != 0:
        raise NoAnswer
    block = int.from_bytes(sound[18:26], "big")                 # 20 bits rate, 3 channels, 5 bits a sample, 36 samples
    rate, samples = block >> 44, block & (1 << 36) - 1
    if not rate or not samples:
        raise NoAnswer
    return samples * 1000 // rate


def heard(raw, length):
    """The words of one answer, "" for a sound without speech, or NoAnswer. Only an answer about the whole sound counts: it names
    the length that was really sent, every phrase lies inside it and follows the one before, and for each channel the joined text
    is exactly its phrases in their order."""
    try:
        doc = json.loads(raw)
        words, phrases, said = [p["text"] for p in doc["combinedPhrases"]], doc["phrases"], doc["durationMilliseconds"]
        joined, spoken, last = {p.get("channel", 0): p["text"] for p in doc["combinedPhrases"]}, {}, {}
        spans = [(p["offsetMilliseconds"], p["durationMilliseconds"]) for p in phrases]
        if type(said) is not int or abs(said - length) > NEAR or not all(type(w) is str for w in words) or not all(type(p["text"]) is str and p["text"].strip() for p in phrases) \
                or not all(type(a) is int and type(n) is int and a >= 0 and n >= 0 and a + n <= length + NEAR for a, n in spans):
            raise ValueError
        for p, (at, _) in zip(phrases, spans):
            c = p.get("channel", 0)
            if at < last.get(c, 0):
                raise ValueError
            last[c], spoken[c] = at, spoken.get(c, "") + "".join(p["text"].split())
        whole = " ".join(w.strip() for w in words if w.strip())
        if len(joined) != len(words) or {c: "".join(t.split()) for c, t in joined.items() if t.strip()} != spoken:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise NoAnswer from None
    return whole


def transcribe(post, token, host, sound, language, seconds):
    """What is said in a finished video of ``seconds``. ``language`` None: whatever language it is."""
    if language is not None and language not in HEARD:
        raise NoAnswer
    length = length_of(sound)
    if abs(length - seconds * 1000) > NEAR:                     # a part of the sound proves nothing about the rest
        raise NoAnswer
    mark = sha256(sound).hexdigest()
    ask = json.dumps({"locales": [HEARD[language]] if language else [], "profanityFilterMode": "None"}).encode()
    body = (b"--" + mark.encode() + b'\r\nContent-Disposition: form-data; name="definition"\r\nContent-Type: application/json\r\n\r\n' + ask
            + b"\r\n--" + mark.encode() + b'\r\nContent-Disposition: form-data; name="audio"; filename="sound.flac"\r\nContent-Type: audio/flac\r\n\r\n' + sound
            + b"\r\n--" + mark.encode() + b"--\r\n")
    try:
        status, data = post(f"{host}/speechtotext/transcriptions:transcribe?api-version={TRANSCRIBE}", limit=4 * 1024 * 1024, seconds=60, body=body,
                            headers={"Authorization": f"Bearer {token()}", "Content-Type": f"multipart/form-data; boundary={mark}", "User-Agent": "video-render-safety"})
    except Exception:
        raise NoAnswer from None
    if status != 200:
        raise NoAnswer
    return heard(data, length)


def _sound_part(sound, code, seconds):
    return "sound", sha256(f"{code}:{seconds}:".encode() + sound).hexdigest()


def _listen(sound, code, seconds, listen, *, project, store, conf, aside):
    """The words of this sound, from the record or asked for now, under the same rule as every other paid question."""
    part = _sound_part(sound, code, seconds)
    words, n = store.answer(project, part, PATIENCE)
    if words is None and n is not None:
        store.spend(project, -(-seconds * conf["sound"] // 3600), conf, aside)
        words = store.ask(project, part, n, lambda: listen(sound, code), Event())
    if words is None:
        raise NoAnswer
    return words


class Known:
    """Names one checked text or picture without its content; ``of``: the item, for where it stands."""

    def __init__(self, kind, sha, of=None):
        self.kind, self.sha = kind, sha
        self.field, self.number, self.language = (of.field, of.number, of.language) if of is not None else (None, None, None)


def _within(more, have):
    """Is nothing in ``more`` worse than what the result was made with?"""
    return more is None or (have is not None and all(more[c] <= have[0][c] for c in CATEGORIES))


def look_at(sha, frames, sound, seconds, language, *, script=None, scene=None, aside=None, project, store, client, conf, listen):
    """The verdict of one finished file. ``frames``: [(second, JPEG)]; ``sound``: FLAC bytes; ``listen(sound, language)``: the
    words; ``script``: what was spoken, for the languages that nobody can hear: then the record of their text checks decides, and
    ``scene``, the original sound that is still under the voice, is listened to by itself. Everything it may cost is counted first,
    from what was set aside under ``aside`` before today's money. What ADMIN released before the work decides nothing here.
    A finding outweighs a gap: refused if anything was refused, else unchecked if anything could not be checked."""
    have = store.verdict(project, sha)
    if have is not None and final(have):
        return have["state"]
    if not frames or len(frames) > MOST_FRAMES:
        raise SafetyRefused("safety_unavailable")
    findings, gap, conf, seen = [], False, {**conf, "override": False}, {}     # a file is released as a whole, never one second of it
    marks, used = [], []                                         # everything this result is made from; used: [(mark, does the result still hold all of it?)]

    def part(items):
        nonlocal gap
        for item in items:
            marks.extend(_mark(m) for m in item.marks)
            used.extend((_mark(m), lambda m=m, key=(item.kind, item.sha): _within(store.answer(project, m)[0], seen.get(key)) and _within((store.known(project, Known(*key)) or (None,))[0], seen.get(key))) for m in item.marks)
        try:
            check(items, project=project, store=store, client=client, conf=conf, releases=False, aside=aside, levels_of=seen, patience=PATIENCE)
        except SafetyRefused as no:
            if str(no) not in ("content_refused", "content_unchecked"):
                raise
            findings.extend(w for w in no.where if w["category"] is not None)
            gap = gap or no.gap or str(no) == "content_unchecked"
    part([Item("frame", at + 1, jpeg) for at, jpeg in frames])
    try:
        read = []
        said = store.text_levels(project, script, language, read) if language in BY_TEXT and script is not None else None
        marks.extend(read)
        used.extend((m, lambda: _within(store.text_levels(project, script, language), seen.get(("words", script)))) for m in read)
        if language is not None and language not in HEARD and said is None:
            raise NoAnswer
        if said is not None:
            seen["words", script] = (said, True)
        if said is not None and judged(said)[0] == REFUSED:      # a released text: the finished sound needs a release of its own
            findings.append(_named(Item("sound", None, "-", language), judged(said)[1]))
        listened, code = (sound, language) if said is None else (scene, None)
        if listened is not None and not gap:                       # a picture has no answer: this file cannot pass now, so nothing more is paid
            words, one = _listen(listened, code, seconds, listen, project=project, store=store, conf=conf, aside=aside), _sound_part(listened, code, seconds)
            marks.append(_mark(one))
            used.append((_mark(one), lambda: store.answer(project, one)[0] == words))
            if words:
                part([Item("sound", None, words, language)])
    except NoAnswer:
        gap = True
    again = store.again(project)[0]                              # read before the answers: what comes after this makes the result open again
    had = {m: again[m] for m in (FULL, *marks) if m in again}
    if not all(holds() for m, holds in used if m in had or FULL in had):
        gap = True                                               # something came while this was worked out: not finished, and looked at again
    parts = sorted(json.dumps([kind, one, {c: found[c] for c in CATEGORIES}, whole], sort_keys=True) for (kind, one), (found, whole) in seen.items())      # what each part is, its four levels, and whether it was read whole
    return store.keep_verdict(project, sha, REFUSED if findings else UNCHECKED if gap else PASSED, findings, whole=not gap, marks=marks, had=had,
                              worst={c: max((found[c] for found, _ in seen.values()), default=0) for c in CATEGORIES},
                              evidence={"parts": len(parts), "sha256": sha256("\n".join(parts).encode()).hexdigest()})
