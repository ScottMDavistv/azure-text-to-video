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


def settings(env):
    """None: off, everything is as in 5.4.4. Otherwise the checked settings, or a refusal that stops new work."""
    if env.get("STUDIO_CONTENT_SAFETY", "") in ("", "0"):
        return None
    try:
        whole = {k: int(env[n]) for k, n in (("text", "STUDIO_SAFETY_TEXT_MICRO_PER_THOUSAND"), ("image", "STUDIO_SAFETY_IMAGE_MICRO_PER_THOUSAND"), ("daily", "STUDIO_SAFETY_DAILY_MICRO"), ("sound", "STUDIO_SAFETY_SOUND_MICRO_PER_HOUR"))
                 if re.fullmatch(r"[1-9][0-9]{0,8}", env.get(n, ""))}
        host, read = env.get("STUDIO_SAFETY_HOST", ""), datetime.fromisoformat(env["STUDIO_SAFETY_PRICES_READ"]).replace(tzinfo=timezone.utc)
        if env["STUDIO_CONTENT_SAFETY"] != "1" or len(whole) != 4 or since(env) is None or not HOST.fullmatch(host):
            raise ValueError
    except (KeyError, ValueError):
        raise SafetyRefused("safety_unavailable") from None
    return {**whole, "host": host, "read": read, "override": env.get("STUDIO_SAFETY_OVERRIDE") == "1"}


def since(env):
    """When the check of finished videos began, or None: never. It is set once, with the first switch-on, and stays when the
    check is switched off again, so nothing that is held back is ever released by a switch."""
    try:
        at = datetime.fromisoformat(env.get("STUDIO_SAFETY_SINCE", ""))
        return at if at.utcoffset() is not None else None
    except ValueError:
        return None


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

    def cost(self, conf):
        return -(-len(self.parts) * conf[self.kind] // 1000)


def _said(reason):
    return type(reason) is str and 3 <= len(reason.strip()) <= 300 and reason.isprintable()


def _worst(findings):
    """{category: the highest level} of every finding, also of those that are too many to list."""
    return {c: max([f["level"] for f in findings if f["category"] == SHOWN[c]], default=0) for c in CATEGORIES}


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
        return self._levels(project, item.kind, item.sha)

    def _levels(self, project, kind, sha):
        doc, _ = self._read(f"decision:{project}:{POLICY}:{kind}:{sha}")
        try:
            ok = doc is not None and (doc["project"], doc["policy"], doc["kind"], doc["sha256"]) == (project, POLICY, kind, sha) \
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

    def keep_text(self, project, script, language):
        """These exact words passed in their own language and in English again. Written before they are spoken."""
        key = f"words:{project}:{POLICY}:{script}:{language}"
        if not self._write(key, {"project": project, "policy": POLICY, "sha256": script, "language": language, "at": self.clock().isoformat()}, None) and not self.text_passed(project, script, language):
            raise SafetyRefused("safety_unavailable")

    def text_passed(self, project, script, language):
        doc, _ = self._read(f"words:{project}:{POLICY}:{script}:{language}")
        return doc is not None and (doc.get("project"), doc.get("policy"), doc.get("sha256"), doc.get("language")) == (project, POLICY, script, language)

    # ---- finished files: one row for the exact bytes of each MP4
    def verdict(self, project, sha):
        """{"state", "findings"} of exactly this file, or None: not looked at yet. A row that does not agree with itself is None."""
        doc, _ = self._read(f"file:{project}:{POLICY}:{sha}")
        try:
            return doc if (doc["project"], doc["policy"], doc["sha256"]) == (project, POLICY, sha) and doc["state"] in (PASSED, REFUSED, UNCHECKED) and type(doc["findings"]) is list else None
        except (KeyError, TypeError):
            return None

    def keep_verdict(self, project, sha, state, findings=(), *, whole=True):
        """Passed is final, and refused when everything was checked. Otherwise another look may follow, and what was refused
        once stays refused. Returns what counts."""
        key, worst = f"file:{project}:{POLICY}:{sha}", _worst(findings)
        for _ in range(8):
            have, etag = self._read(key)
            if have is not None and final(have):
                return have["state"]
            if have is not None and have.get("state") == REFUSED:
                state, findings, worst = REFUSED, findings or have["findings"], {c: max(worst[c], have["worst"][c]) for c in CATEGORIES}
            if self._write(key, {"project": project, "policy": POLICY, "sha256": sha, "state": state, "findings": list(findings)[:60], "worst": worst, "whole": whole, "at": self.clock().isoformat()}, etag):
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

    def _let_go(self, key, project, sha, found, who, reason):
        doc = {"project": project, "policy": POLICY, "sha256": sha, "who": who, "reason": reason.strip(), "levels": found, "at": self.clock().isoformat()}
        if not self._write(key, doc, None) and not self._gone(key, project, sha):
            raise SafetyRefused("safety_unavailable")

    def _gone(self, key, project, sha):
        doc, _ = self._read(key)
        return doc is not None and (doc.get("project"), doc.get("policy"), doc.get("sha256")) == (project, POLICY, sha)

    def released(self, project, sha):
        return self._gone(f"release:{project}:{POLICY}:{sha}", project, sha)

    def release_item(self, project, kind, sha, *, who, reason):
        """The same for one text or picture before paid work, by the levels that are on record for exactly it."""
        found = self._levels(project, kind, sha)
        if found is None or not overridable(found) or not _said(reason):
            raise SafetyRefused("override_not_allowed")
        self._let_go(f"allowed:{project}:{POLICY}:{kind}:{sha}", project, sha, found, who, reason)

    def item_released(self, project, kind, sha):
        return self._gone(f"allowed:{project}:{POLICY}:{kind}:{sha}", project, sha)

    def may_be_released(self, project, sha):
        """Refused, not released yet, and below every fixed limit."""
        return self._file_levels(project, sha) is not None and not self.released(project, sha)

    # ---- the private look at a file that is held back, before it may be released
    def begin_viewing(self, project, sha, *, who, quote, version):
        if not self.may_be_released(project, sha):
            raise SafetyRefused("override_not_allowed")
        now, vid = self.clock(), str(uuid4())
        doc = {"project": project, "id": vid, "sha256": sha, "who": who, "quote": quote, "version": version, "began": now.isoformat(),
               "ends": (now + VIEWING).isoformat(), "looks": [], "used": None}
        if not self._write(f"viewing:{project}:{vid}", doc, None):
            raise SafetyRefused("safety_unavailable")
        return doc

    def _viewing(self, project, vid, who):
        doc, etag = self._read(f"viewing:{project}:{vid}")
        if doc is None or (doc["project"], doc["id"], doc["who"]) != (project, vid, who) or self.clock() >= datetime.fromisoformat(doc["ends"]) or doc["used"] is not None:
            raise SafetyRefused("viewing_over")
        return doc, etag

    def look(self, project, vid, *, who):
        """One part of the file is asked for: recorded first, then sent."""
        for _ in range(8):
            doc, etag = self._viewing(project, vid, who)
            if len(doc["looks"]) >= LOOKS:
                raise SafetyRefused("viewing_over")
            if self._write(f"viewing:{project}:{vid}", {**doc, "looks": [*doc["looks"], self.clock().isoformat()]}, etag):
                return doc
        raise SafetyRefused("safety_unavailable")

    def use_viewing(self, project, vid, *, who, sha, reason):
        """The session is used up first, so that two presses can never release twice or something else."""
        doc, etag = self._viewing(project, vid, who)
        if doc["sha256"] != sha or not doc["looks"] or not _said(reason) or not self.may_be_released(project, sha):
            raise SafetyRefused("override_not_allowed")
        if not self._write(f"viewing:{project}:{vid}", {**doc, "used": self.clock().isoformat()}, etag):
            raise SafetyRefused("viewing_over")
        self.release(project, sha, who=who, reason=reason)

    def may_be_seen(self, project, shas):
        """Every one of these files has passed or was released; else a refusal that names the state."""
        for sha in shas:
            have = self.verdict(project, sha)
            state = have["state"] if have else None
            if state != PASSED and not (state == REFUSED and self.released(project, sha)):
                raise SafetyRefused("content_held" if state == REFUSED else "content_not_checked")

    def spent(self, project):
        doc, _ = self._read("budget:" + project)
        return doc["spent"] if doc is not None and doc["day"] >= self.clock().date().isoformat() else 0


def _named(item, offence=None, may=False):
    """``may``: ADMIN can release it, so its kind and fingerprint are named too. Both say nothing about the words."""
    return {**({"item": item.sha, "kind": item.kind} if may else {}), "field": item.field, "number": item.number, "language": item.language, "category": SHOWN[offence[0]] if offence else None, "level": offence[1] if offence else None}


def check(items, *, project, store, client, conf, ask=True, passed=()):
    """Every item has passed, or SafetyRefused names each one that has not: ``content_refused`` if any was refused, else
    ``content_unchecked``. ``ask`` False: only decisions that exist count, and nothing is asked or paid. ``passed``:
    [(script, language)] that is on record as checked when, and only when, every item here passed."""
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
        elif judged(have)[0] == REFUSED and not (overridable(have) and store.item_released(project, item.kind, item.sha)):
            refused.append(_named(item, judged(have)[1], conf.get("override", False) and overridable(have)))
    if refused:
        raise SafetyRefused("content_refused", refused, gap=bool(unchecked))
    if unchecked:
        raise SafetyRefused("content_unchecked", unchecked)
    for script, language in passed:
        store.keep_text(project, script, language)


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
            out.append(Item("shot", place, brief + "\n" + prompt))
        out.extend(Item("picture", place, picture(r), shrink=shrink) for r in shot.references or ())
    return out


# Microsoft did not train and test its text check for these; they also need the translation back into English (ADMIN)
LESS_SURE = frozenset({"uk", "sv", "ar", "ko"})


def script_items(script, languages):
    """Every line of a voice-over in every language that will be spoken or shown as a caption."""
    return [Item("line", n, line["text"][c], c) for c in languages for n, line in enumerate(script["lines"], 1)]


# ------------------------------------------------------------------------------- finished videos (R197, R198)
# what Azure's sound recognition lists for its fast model. The others cannot be heard again, so their sound stays "could not
# be checked", unless the exact words that were spoken passed all three text checks (ADMIN, December 31, 2026)
HEARD = {"en": "en-US", "fr": "fr-FR", "de": "de-DE", "it": "it-IT", "ja": "ja-JP", "zh": "zh-CN", "ko": "ko-KR", "es": "es-ES"}
TRANSCRIBE = "2025-10-15"
BY_TEXT = frozenset({"uk", "sv", "ar"})
MOST_FRAMES = 240


def heard(raw):
    """The words of one answer, "" for a sound without speech, or NoAnswer."""
    try:
        doc = json.loads(raw)
        words = [p["text"] for p in doc["combinedPhrases"]]
        if type(doc["durationMilliseconds"]) is not int or doc["durationMilliseconds"] <= 0 or not all(type(w) is str for w in words):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise NoAnswer from None
    return " ".join(w.strip() for w in words if w.strip())


def transcribe(post, token, host, sound, language):
    """What is said in a finished video. ``language`` None: whatever language it is."""
    if language is not None and language not in HEARD:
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
    return heard(data)


def look_at(sha, frames, sound, seconds, language, *, script=None, project, store, client, conf, listen):
    """The verdict of one finished file. ``frames``: [(second, JPEG)]; ``sound``: FLAC bytes; ``listen(sound, language)``: the
    words; ``script``: what was spoken, for the languages that nobody can hear. Everything it may cost is counted first. A finding outweighs a gap: refused if anything was refused, else
    unchecked if anything could not be checked."""
    have = store.verdict(project, sha)
    if have is not None and final(have):
        return have["state"]
    if not frames or len(frames) > MOST_FRAMES:
        raise SafetyRefused("safety_unavailable")
    findings, gap, conf = [], False, {**conf, "override": False}     # a file is released as a whole, never one second of it

    def part(items):
        nonlocal gap
        try:
            check(items, project=project, store=store, client=client, conf=conf)
        except SafetyRefused as no:
            if str(no) not in ("content_refused", "content_unchecked"):
                raise
            findings.extend(no.where if str(no) == "content_refused" else [])
            gap = gap or no.gap or str(no) == "content_unchecked"
    part([Item("frame", at + 1, jpeg) for at, jpeg in frames])
    try:
        by_text = language in BY_TEXT and script is not None and store.text_passed(project, script, language)
        if language is not None and language not in HEARD and not by_text:
            raise NoAnswer
        if not by_text:
            store.spend(project, -(-seconds * conf["sound"] // 3600), conf["daily"])
        words = "" if by_text else listen(sound, language)
        if words:
            part([Item("sound", None, words, language)])
    except NoAnswer:
        gap = True
    return store.keep_verdict(project, sha, REFUSED if findings else UNCHECKED if gap else PASSED, findings, whole=not gap)
