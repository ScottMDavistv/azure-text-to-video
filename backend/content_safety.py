"""Release 5.5: content safety (R157, R194, R195, R199, R200, R257). ADMIN's policy of December 31, 2026.

Every decision belongs to the exact bytes it was made for (their SHA-256), one project, one kind and one policy version.
Only a complete answer of Azure for all four categories can pass. A missing, late, odd or unclear one is "unchecked": it
never passes, and it is no refusal either; the same thing can be checked again. Nothing here renders, speaks or approves.

Money: checks have a daily limit of their own. The most a check can cost is counted, in one conditional write, before
its first request, and it stays counted whatever becomes of the request. So an unclear one is never free and never lost.
No text, picture or address is logged, stored or put into an error: only fingerprints, categories and levels.

Off unless ``STUDIO_CONTENT_SAFETY=1``. A half or oddly configured check is not "off": then nothing passes.
"""
import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256

PARTITION = "content-safety-v1"
POLICY = "2026-12-31.1"
# refused from this level on. Azure's four steps are 0, 2, 4 and 6. Only ADMIN changes these, and then POLICY changes too.
REFUSED_FROM = {"Sexual": 2, "Hate": 2, "SelfHarm": 2, "Violence": 4}
NEVER_OVERRIDDEN_FROM = {"Sexual": 4, "Hate": 6, "SelfHarm": 6, "Violence": 6}
CATEGORIES = tuple(REFUSED_FROM)
SHOWN = {"Sexual": "sexual", "Hate": "hate", "SelfHarm": "self_harm", "Violence": "violence"}
LEVELS = (0, 2, 4, 6)
API = "2024-09-01"
PIECE, OVERLAP = 1000, 100                                     # one billed record; Azure is surer about short texts
MAX_TEXT, MAX_IMAGE = 60_000, 4 * 1024 * 1024
MAX_ITEMS = 400
AT_ONCE = 8
HOST = re.compile(r"https://[a-z0-9-]{2,64}\.cognitiveservices\.azure\.com")
SHA = re.compile(r"[0-9a-f]{64}")
PASSED, REFUSED, UNCHECKED = "passed", "refused", "unchecked"


class SafetyRefused(Exception):
    """A fixed code and where: [{"field", "number", "category", "level"}]. Never the words themselves."""

    def __init__(self, code, where=()):
        super().__init__(code)
        self.where = list(where)


class NoAnswer(Exception):
    """No usable answer. Nothing may be concluded."""


def settings(env):
    """None: off, everything is as in 5.4.4. Otherwise the checked settings, or a refusal that stops new work."""
    if env.get("STUDIO_CONTENT_SAFETY", "") in ("", "0"):
        return None
    try:
        whole = {k: int(env[n]) for k, n in (("text", "STUDIO_SAFETY_TEXT_MICRO_PER_THOUSAND"), ("image", "STUDIO_SAFETY_IMAGE_MICRO_PER_THOUSAND"), ("daily", "STUDIO_SAFETY_DAILY_MICRO"))
                 if re.fullmatch(r"[1-9][0-9]{0,8}", env.get(n, ""))}
        host, read = env.get("STUDIO_SAFETY_HOST", ""), datetime.fromisoformat(env["STUDIO_SAFETY_PRICES_READ"]).replace(tzinfo=timezone.utc)
        if env["STUDIO_CONTENT_SAFETY"] != "1" or len(whole) != 3 or not HOST.fullmatch(host):
            raise ValueError
    except (KeyError, ValueError):
        raise SafetyRefused("safety_unavailable") from None
    return {**whole, "host": host, "read": read}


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
    """``field``: a fixed word for where it stands; ``number``: the shot or line, or None. ``data``: a text or a picture's bytes."""

    def __init__(self, field, number, data, language=None):
        self.field, self.number, self.data, self.language = field, number, data, language
        self.kind = "text" if type(data) is str else "image"
        self.sha = sha256(data.encode() if self.kind == "text" else data).hexdigest()
        self.parts = pieces(data) if self.kind == "text" else [_small(data)]

    def cost(self, conf):
        return -(-len(self.parts) * conf[self.kind] // 1000)


def _small(data):
    """What is sent to Azure: the picture itself, or the same picture smaller when it is over Azure's limit. The decision
    always belongs to the original bytes."""
    if type(data) is bytes and 0 < len(data) <= MAX_IMAGE:
        return data
    from io import BytesIO

    from PIL import Image
    try:
        with Image.open(BytesIO(data)) as im:
            im = im.convert("RGB")
            im.thumbnail((1600, 1600))
            out = BytesIO()
            im.save(out, "JPEG", quality=88)
    except Exception:                                           # Pillow raises many types
        raise SafetyRefused("safety_unavailable") from None
    if not 0 < out.tell() <= MAX_IMAGE:
        raise SafetyRefused("safety_unavailable")
    return out.getvalue()


class Store:
    """Decisions and the day's money, in the table of the finished-video versions, in a partition of their own."""

    def __init__(self, table, *, clock=lambda: datetime.now(timezone.utc)):
        self.t, self.clock = table, clock

    def _read(self, key):
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            row = self.t.get_entity(partition_key=PARTITION, row_key=key, retry_total=0)
        except ResourceNotFoundError:
            return None, None
        except AzureError:
            raise SafetyRefused("safety_unavailable") from None
        return json.loads(row["doc"]), row.metadata["etag"]

    def _write(self, key, doc, etag):
        """True, or False when somebody else was first."""
        from azure.core import MatchConditions
        from azure.core.exceptions import AzureError, HttpResponseError
        row = {"PartitionKey": PARTITION, "RowKey": key, "project": doc["project"], "doc": json.dumps(doc, sort_keys=True, separators=(",", ":"))}
        op = ("create", row) if etag is None else ("update", row, {"mode": "replace", "etag": etag, "match_condition": MatchConditions.IfNotModified})
        try:
            self.t.submit_transaction([op], retry_total=0)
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

    def known(self, project, item):
        """The complete levels of exactly this, or None. A row that does not agree with itself counts as none."""
        doc, _ = self._read(self._key(project, item))
        try:
            ok = doc is not None and (doc["project"], doc["policy"], doc["kind"], doc["sha256"]) == (project, POLICY, item.kind, item.sha) \
                and set(doc["levels"]) == set(CATEGORIES) and all(type(v) is int and v in LEVELS for v in doc["levels"].values())
        except (KeyError, TypeError):
            ok = False
        return doc["levels"] if ok else None

    def keep(self, project, item, found):
        """Written once; a decision is never replaced by a milder one. Returns what counts."""
        doc = {"project": project, "policy": POLICY, "kind": item.kind, "sha256": item.sha, "levels": found, "at": self.clock().isoformat()}
        if self._write(self._key(project, item), doc, None):
            return found
        have = self.known(project, item)
        if have is None:
            raise SafetyRefused("safety_unavailable")
        return have

    def spend(self, project, micro, daily):
        """Counts ``micro`` for today before anything is asked. It is never given back."""
        for _ in range(8):
            doc, etag = self._read("budget:" + project)
            day = self.clock().date().isoformat()
            doc = doc if doc is not None and doc["day"] >= day else {"project": project, "day": day, "spent": 0}
            if doc["spent"] + micro > daily:
                raise SafetyRefused("safety_limit_reached")
            if self._write("budget:" + project, {**doc, "spent": doc["spent"] + micro}, etag):
                return
        raise SafetyRefused("safety_unavailable")

    def spent(self, project):
        doc, _ = self._read("budget:" + project)
        return doc["spent"] if doc is not None and doc["day"] >= self.clock().date().isoformat() else 0


def _named(item, offence=None):
    return {"field": item.field, "number": item.number, "language": item.language, "category": SHOWN[offence[0]] if offence else None, "level": offence[1] if offence else None}


def check(items, *, project, store, client, conf, ask=True):
    """Every item has passed, or SafetyRefused names each one that has not: ``content_refused`` if any was refused, else
    ``content_unchecked``. ``ask`` False: only decisions that exist count, and nothing is asked or paid."""
    if not 0 < len(items) <= MAX_ITEMS:
        raise SafetyRefused("safety_unavailable")
    found, open_ = {}, {}
    for item in items:
        if (item.kind, item.sha) not in found and (item.kind, item.sha) not in open_:
            have = store.known(project, item)
            (found if have is not None else open_)[(item.kind, item.sha)] = have if have is not None else item
    if open_ and ask:
        if not timedelta(0) <= store.clock() - conf["read"] <= timedelta(days=30):
            raise SafetyRefused("price_too_old")
        store.spend(project, sum(item.cost(conf) for item in open_.values()), conf["daily"])
        def asked(item):
            try:
                return [getattr(client, item.kind)(part) for part in item.parts]
            except NoAnswer:
                return None                                     # the others are still asked: the owner sees everything at once
        with ThreadPoolExecutor(AT_ONCE) as pool:
            answers = list(pool.map(asked, open_.values()))
        for (key, item), seen in zip(open_.items(), answers, strict=True):
            if seen is None:
                continue
            found[key] = store.keep(project, item, {c: max(s[c] for s in seen) for c in CATEGORIES})
    refused, unchecked = [], []
    for item in items:
        have = found.get((item.kind, item.sha))
        if have is None:
            unchecked.append(_named(item))
        elif judged(have)[0] == REFUSED:
            refused.append(_named(item, judged(have)[1]))
    if refused:
        raise SafetyRefused("content_refused", refused)
    if unchecked:
        raise SafetyRefused("content_unchecked", unchecked)


# ------------------------------------------------------------------------------- what is checked before paid work
def quote_items(quote, picture):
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
            out.append(Item("shot", place, brief + "\n" + prompt))
        out.extend(Item("picture", place, picture(r)) for r in shot.references or ())
    return out


# Microsoft did not train and test its text check for these; they also need the translation back into English (ADMIN)
LESS_SURE = frozenset({"uk", "sv", "ar", "ko"})


def script_items(script, languages):
    """Every line of a voice-over in every language that will be spoken or shown as a caption."""
    return [Item("line", n, line["text"][c], c) for c in languages for n, line in enumerate(script["lines"], 1)]
