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
    (re.compile(rf"/projects/(?P<project>{ID})/film-scripts/parsed\Z"), "lv-script-parsed", 200),
    (re.compile(rf"/projects/(?P<project>{ID})/film-scripts\Z"), "lv-script", 201),
    (re.compile(rf"/projects/(?P<project>{ID})/film-descriptions\Z"), "lv-description", 202),
    (re.compile(rf"/projects/(?P<project>{ID})/film-checks\Z"), "lv-film-check", 202),                       # 5.5
    (re.compile(rf"/projects/(?P<project>{ID})/content-overrides\Z"), "lv-item-release", 200),               # 5.5 (R259): the next three
    (re.compile(rf"/projects/(?P<project>{ID})/film-viewings\Z"), "lv-viewing", 201),
    (re.compile(rf"/projects/(?P<project>{ID})/film-viewings/{ID}/release\Z"), "lv-film-release", 200),
    (re.compile(rf"/projects/(?P<project>{ID})/film-versions/preview\Z"), "lv-version-preview", 200),
    (re.compile(rf"/projects/(?P<project>{ID})/film-versions\Z"), "lv-version", 202),
    (re.compile(rf"/projects/(?P<project>{ID})/film-services/start\Z"), "lv-services-start", 200),
)
# Stop and the report: always open to a signed-in owner, whatever switch is off, so a Stop is never refused for that.
STOP = ((re.compile(rf"/projects/(?P<project>{ID})/film-services/stop\Z"), "lv-services-stop", 200),)
SERVICES = routes.Route("lv-services", re.compile(rf"/projects/(?P<project>{ID})/film-services\Z"), True, "json", None)
NO_BODY = frozenset({"lv-services-stop", "lv-services-start"})
BODY_LIMITS = {LOGO: 5 * 1024 * 1024, "lv-logo-treated": 1024, "lv-script-parsed": 256 * 1024, "lv-script": 768 * 1024, "lv-description": 1024, "lv-film-check": 1024, "lv-item-release": 4096, "lv-viewing": 1024, "lv-film-release": 4096, "lv-version-preview": 16 * 1024, "lv-version": 16 * 1024, "lv-services-stop": 0, "lv-services-start": 0}
_ONE = rf"/projects/(?P<project>{ID})/film-versions/{ID}"
FILE = routes.Route("lv-version-file", re.compile(_ONE + r"/file(?:/(?:[a-z]{2}|all))?\Z"), True, "video", None)
VIEWING = routes.Route("lv-viewing-video", re.compile(rf"/projects/(?P<project>{ID})/film-viewings/{ID}/video\Z"), True, "video", None)
READS = (VIEWING, routes.Route("lv-version-list", re.compile(rf"/projects/(?P<project>{ID})/film-versions\Z"), True, "json", None),
         routes.Route("lv-version-read", re.compile(_ONE + r"\Z"), True, "json", None),
         routes.Route("lv-version-stills", re.compile(_ONE + r"/stills\Z"), True, "json", None),
         routes.Route("lv-version-words", re.compile(_ONE + r"/words\Z"), True, "json", None),
         routes.Route("lv-version-captions", re.compile(_ONE + r"/captions\Z"), True, "json", None), FILE)
NAMES = frozenset(BODY_LIMITS) | {"lv-services", "lv-version-list", "lv-version-read", "lv-version-stills", "lv-version-words", "lv-version-captions"}
REASONS = frozenset({
    "logo_invalid", "logo_too_large", "logo_too_small", "logo_empty", "logo_background_not_plain", "logo_missing", "logo_changed", "logo_settings_invalid",
    "logo_time_invalid", "logo_times_overlap", "logo_too_tall", "film_missing", "film_changed", "confirm_mismatch", "approval_too_late", "price_changed",
    "price_too_old", "daily_limit_reached", "preview_limit_reached", "settings_changed", "storage_full", "version_id_used", "settings_too_large",
    "script_invalid", "script_too_long", "script_changed", "script_missing", "shot_without_text", "shot_repeated", "shot_unknown", "shots_out_of_order", "translation_missing",
    "sentence_too_long", "voice_settings_invalid", "words_settings_invalid", "line_too_long", "services_off", "version_too_expensive", "services_changed", "another_being_made", "services_stopped",
    "content_held", "content_not_checked", "override_off", "override_not_allowed", "sign_in_again", "viewing_over", "one_file_too_large", "one_file_there", "too_much_for_one_run", "not_enough_disk", "version_missing", "file_missing"})
_ENDED = REASONS | {"media_refused", "took_too_long", "film_unreadable", "film_unexpected", "version_unexpected", "stopped_too_often", "storage_unavailable",
                    "not_enough_disk", "published_too_late",
                    "service_unavailable", "speech_refused", "translation_refused", "content_refused", "content_unchecked", "safety_unavailable", "safety_limit_reached", "model_refused", "over_the_approved_amount"}
STATES = frozenset({"intent", "approved", "expired", "ready", "failed"})
KINDS = ("film", "stills", "voice", "words", "one")
LANGUAGES = ("en", "fr", "de", "it", "uk", "sv", "ja", "zh", "ko", "ar", "es")
_VOICE = re.compile(r"[a-z]{2}-[A-Z]{2}-[A-Za-z]{2,30}(?:Neural|:DragonHDLatestNeural)")
TONES = ("calm", "warm", "lively")
MAX_TEXT = 40_000
MAX_APPEARANCES = 12                 # as in the API: one for each shot of a two-minute film
_SHOWN = {"start_ms", "end_ms", "position", "width_percent", "fade_in_ms", "fade_out_ms", "black_from_ms", "black_to_ms"}
_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "center")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00\Z")


def _time(v):
    return type(v) is str and _TIME.fullmatch(v) is not None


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
    return type(rows) is list and 1 <= len(rows) <= MAX_APPEARANCES and all(map(_appearance, rows))


def _text(v, high=MAX_TEXT):
    return type(v) is str and 1 <= len(v) <= high


def _language(v):
    return type(v) is str and v in LANGUAGES


def _lines(rows, languages=None):
    return (type(rows) is list and 1 <= len(rows) <= 200 and all(
        type(r) is dict and set(r) == {"shot", "text"} and (r["shot"] is None or (_whole(r["shot"], 999) and r["shot"] > 0))
        and (_text(r["text"]) if languages is None else type(r["text"]) is dict and languages in r["text"] and all(_language(k) and _text(t) for k, t in r["text"].items())) for r in rows))


def _voice(d, *, billed=False):
    """``billed``: what the server made of a request. Only there may the one file (5.5) be named; nobody asks for it."""
    keys = {"language", "voice"} | ({"billed"} if billed else set())
    return (type(d) is dict and set(d) - ({"together", "tone"} if billed else {"tone"}) == {"script", "languages", "scene_percent", "captions"} and d.get("together", True) is True and d.get("tone", "calm") in TONES and _sha(d["script"]) and _whole(d["scene_percent"], 100) and type(d["captions"]) is bool
            and type(d["languages"]) is list and 1 <= len(d["languages"]) <= len(LANGUAGES)
            and all(type(r) is dict and set(r) == keys and _language(r["language"]) and type(r["voice"]) is str and _VOICE.fullmatch(r["voice"]) is not None
                    and (not billed or _whole(r["billed"], 10**6)) for r in d["languages"]))


def _words(d, *, asked=True):
    if type(d) is not dict:
        return False
    if d.get("task") == "describe":                             # the API alone makes these
        return not asked and set(d) == {"task", "script"} and _sha(d["script"])
    if d.get("task") == "logo":
        return set(d) == {"task", "description"} and _text(d["description"], 1000)
    if d.get("task") == "translate":
        return set(d) == {"task", "script", "to"} and _sha(d["script"]) and type(d["to"]) is list and 1 <= len(d["to"]) <= 10 and all(map(_language, d["to"]))
    return (d.get("task") == "shorten" and set(d) == {"task", "script", "language", "line", "characters"} and _sha(d["script"]) and _language(d["language"])
            and _whole(d["line"], 200) and d["line"] > 0 and _whole(d["characters"], MAX_TEXT))


_PARTS = {"film": ({"logo"},), "stills": ({"logo"},), "voice": ({"voice"}, {"voice", "logo"}), "words": ({"words"},), "one": (set(),)}


def payload_ok(name, d):
    if name in NO_BODY:
        return d == {}
    if name == "lv-script-parsed":
        return set(d) == {"script"} and _text(d["script"], 20_000)
    if name == "lv-script":
        return set(d) == {"source", "lines"} and _language(d["source"]) and _lines(d["lines"], d["source"])
    if name == "lv-description":
        return set(d) == {"quote_id"} and bool(canonical_uuid(d["quote_id"]))
    if name == "lv-film-check":
        return set(d) == {"quote_id", "version_id", "again"} and bool(canonical_uuid(d["quote_id"])) and (d["version_id"] is None or bool(canonical_uuid(d["version_id"]))) and type(d["again"]) is bool
    if name == "lv-viewing":
        return set(d) == {"quote_id", "version_id", "item"} and bool(canonical_uuid(d["quote_id"])) and (d["version_id"] is None or bool(canonical_uuid(d["version_id"]))) and _sha(d["item"])
    if name in ("lv-item-release", "lv-film-release"):
        return set(d) == {"item", "reason"} | ({"kind"} if name == "lv-item-release" else {"looked"}) and d.get("looked", True) is True and _sha(d["item"]) and type(d["reason"]) is str and 3 <= len(d["reason"].strip()) <= 300 and d.get("kind", "text") in ("text", "image")
    if name == "lv-logo-treated":
        return set(d) == {"remove_background", "white"} and all(type(v) is bool for v in d.values())
    keys = {"kind", "quote_id", "logo", "voice", "words"} | ({"version_id", "settings_digest", "maximum_micro", "approve_before"} if name == "lv-version" else set())
    if d.get("kind") == "one":                                  # 5.5: the finished voice-over it is made from, and nothing else
        if not canonical_uuid(d.get("from")):
            return False
        keys.add("from")
    return (name in ("lv-version-preview", "lv-version") and set(d) == keys and type(d["kind"]) is str and d["kind"] in KINDS and bool(canonical_uuid(d["quote_id"]))
            and {k for k in ("logo", "voice", "words") if d[k] is not None} in _PARTS[d["kind"]]
            and (d["logo"] is None or (type(d["logo"]) is dict and set(d["logo"]) == {"image", "appearances"} and _sha(d["logo"]["image"]) and _appearances(d["logo"]["appearances"])))
            and (d["voice"] is None or _voice(d["voice"])) and (d["words"] is None or _words(d["words"]))
            and (name != "lv-version" or (bool(canonical_uuid(d["version_id"])) and _sha(d["settings_digest"]) and _whole(d["maximum_micro"]) and _time(d["approve_before"]))))


def _logo(d):
    _need(type(d) is dict and set(d) == {"image", "width", "height", "light"} and _sha(d["image"]) and all(_whole(d[k], 1280) for k in ("width", "height", "light")))
    return d


def _one(d):
    """5.5: the one file of a finished voice-over: which one, its languages in order, and the fingerprints of its files."""
    if type(d) is not dict or set(d) != {"from", "languages", "captions", "files"} or not canonical_uuid(d["from"]) or type(d["captions"]) is not bool \
            or type(d["languages"]) is not list or not 1 <= len(d["languages"]) == len(set(map(str, d["languages"]))) or not all(map(_language, d["languages"])) or type(d["files"]) is not list:
        return False
    names = [f"voice-{c}.mp4" for c in d["languages"]] + [f"captions-{c}.srt" for c in d["languages"] if d["captions"]]
    return all(type(f) is dict and set(f) == {"name", "size_bytes", "sha256"} and _whole(f["size_bytes"]) and _sha(f["sha256"]) for f in d["files"]) and [f["name"] for f in d["files"]] == names


def _settings(d):
    if type(d) is dict and "one" in d:                          # nothing paid can stand beside it
        _need(set(d) == {"one"} and _one(d["one"]))
        return d
    _need(type(d) is dict and set(d) - {"units", "services"} in ({"logo"}, {"voice"}, {"voice", "logo"}, {"words"}) and ("units" in d) == ("services" in d) == bool({"voice", "words"} & set(d)))
    if "logo" in d:
        _need(type(d["logo"]) is dict)
        _logo({k: v for k, v in d["logo"].items() if k != "appearances"})
        _need(_appearances(d["logo"].get("appearances")))
    _need(("voice" not in d or _voice(d["voice"], billed=True)) and ("words" not in d or _words(d["words"], asked=False)))
    if "units" in d:
        _need(_sha(d["services"]))
        _need(type(d["units"]) is dict and d["units"] and set(d["units"]) <= {"speech", "speech_hd", "translate", "model_in", "model_out"} and all(map(_whole, d["units"].values())))
    return d


def _money(d):
    _need(type(d) is dict and set(d) == {"spent_micro", "reserved_micro", "daily_micro", "preview_spent_micro", "preview_reserved_micro",
                                           "preview_daily_micro", "stored_bytes", "storage_bytes"} and all(map(_whole, d.values())))
    return d


def _long(rows):
    return (type(rows) is list and len(rows) <= len(LANGUAGES) and all(
        type(r) is dict and set(r) == {"language", "count", "lines"} and _language(r["language"]) and _whole(r["count"], 200) and type(r["lines"]) is list
        and len(r["lines"]) == min(r["count"], 20) > 0
        and all(type(x) is dict and set(x) == {"line", "over_ms"} and _whole(x["line"], 200) and _whole(x["over_ms"], 10**7) for x in r["lines"]) for r in rows)
        and len({r["language"] for r in rows}) == len(rows))


def _notes(d):
    if type(d) is dict and set(d) == {"lines"}:                 # the lines that did not fit, by number only
        _need(_long(d["lines"]))
        return d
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
          and _sha(d["settings_digest"]) and type(d["files"]) is list and len(d["files"]) <= 34 and (d["state"] == "ready") == bool(d["files"])
          and all(type(f) is dict and set(f) == {"name", "type", "size_bytes", "sha256"} and type(f["name"]) is str and re.fullmatch(r"version\.mp4|still-(?:[1-9]|1[0-2])\.jpg|words\.json|voice-(?:[a-z]{2}|all)\.mp4|captions-[a-z]{2}\.(?:vtt|srt)", f["name"])
                  and f["type"] in ("video/mp4", "image/jpeg", "application/json", "text/vtt", "application/x-subrip") and _whole(f["size_bytes"]) and _sha(f["sha256"]) for f in d["files"]))
    _settings(d["settings"])
    _need(("one" in d["settings"]) == (d["kind"] == "one"))
    _notes(d["notes"])
    return d


def _services(d):
    if type(d) is dict and d.get("installed") is False:       # said by the API itself, never concluded from an error
        _need(set(d) == {"installed"})
        return d
    _need(type(d) is dict and set(d) == {"stopped", "stopped_at", "running", "waiting", "running_until", "runs_today", "failed", "money", "as_of"}
          and type(d["stopped"]) is bool and (d["stopped_at"] is not None) == d["stopped"] and (d["stopped_at"] is None or _time(d["stopped_at"]))
          and all(_whole(d[k], 10**6) for k in ("running", "waiting", "runs_today"))
          and (d["running_until"] is not None) == (d["running"] > 0) and (d["running_until"] is None or _time(d["running_until"])) and _time(d["as_of"])
          and type(d["failed"]) is list and len(d["failed"]) <= 10
          and all(type(f) is dict and set(f) == {"version_id", "kind", "reason", "ended_at"} and bool(canonical_uuid(f["version_id"])) and f["kind"] in KINDS
                  and (f["reason"] is None or f["reason"] in _ENDED) and _time(f["ended_at"]) for f in d["failed"]))
    if d["money"] is not None:                                  # its settings are not valid; Stop works all the same
        _money(d["money"])
    return d


def _finding(r):
    """5.5 (R257): a second of the picture, or the sound in one language. What was seen or said never."""
    return (type(r) is dict and set(r) == {"field", "number", "language", "category", "level"} and r["field"] in ("frame", "sound") and (r["language"] is None or _language(r["language"]))
            and (r["number"] is None or (_whole(r["number"], 3600) and r["number"] > 0)) and r["category"] in ("sexual", "hate", "self_harm", "violence") and type(r["level"]) is int and r["level"] in (2, 4, 6))


def receipt(name, d, sent):
    """The API's answer to a write, checked against what was asked."""
    if name in NO_BODY:
        _services(d)
        _need(d["stopped"] == (name == "lv-services-stop") if "stopped" in d else name == "lv-services-stop")
        return d
    if name in (LOGO, "lv-logo-treated"):
        return _logo(d)
    if name == "lv-script-parsed":
        _need(set(d) == {"lines"} and _lines(d["lines"]))
        return d
    if name == "lv-script":
        _need(set(d) == {"script", "lines", "languages"} and _sha(d["script"]) and d["lines"] == len(sent["lines"]) and d["languages"] == sorted(sent["lines"][0]["text"]))
        return d
    if name == "lv-description":
        _version(d)
        _need(d["quote_id"] == sent["quote_id"] and d["settings"].get("words", {}).get("task") == "describe")
        return d
    if name == "lv-film-check":
        may = d.get("may_release", [])
        _need(type(may) is list and len(may) <= 20 and all(type(m) is dict and set(m) == {"item", "language"} and _sha(m["item"]) and (m["language"] is None or _language(m["language"])) for m in may)
              and (("may_release" in d) == ("incomplete" in d)) and ("may_release" not in d or d["state"] == "refused") and type(d.get("incomplete", False)) is bool)
        _need(set(d) - {"may_release", "incomplete"} == {"quote_id", "version_id", "state", "findings"} and (d["quote_id"], d["version_id"]) == (sent["quote_id"], sent["version_id"])
              and d["state"] in ("before", "checking", "passed", "released", "refused", "unchecked") and type(d["findings"]) is list and len(d["findings"]) <= 800
              and bool(d["findings"]) == (d["state"] == "refused") and all(map(_finding, d["findings"])))
        return {**d, "findings": d["findings"][:60]}
    if name == "lv-viewing":
        _need(set(d) == {"viewing_id", "item", "ends_at"} and bool(canonical_uuid(d["viewing_id"])) and d["item"] == sent["item"] and _time(d["ends_at"]))
        return d
    if name in ("lv-item-release", "lv-film-release"):
        _need(d == {"item": sent["item"], "released": True})
        return d
    if name == "lv-version-preview":
        _need(_long(d.get("probably_too_long")) and set(d) == {"probably_too_long", "kind", "quote_id", "seconds", "settings", "settings_digest", "maximum_micro", "money", "approve_before"} and _time(d["approve_before"]) and _sha(d["settings_digest"])
              and _whole(d["maximum_micro"]) and _whole(d["seconds"], 3600))
        _money(d["money"])
        _settings(d["settings"])
    else:
        _version(d)
        _need((d["version_id"], d["settings_digest"], d["maximum_micro"]) == (sent["version_id"], sent["settings_digest"], sent["maximum_micro"]))
    s, spoken = d["settings"], d["settings"].get("voice")
    _need((d["kind"], d["quote_id"]) == (sent["kind"], sent["quote_id"]) and s.get("words") == sent["words"] and ("one" in s) == (d["kind"] == "one") and s.get("one", {}).get("from") == sent.get("from")
          and ({k: s["logo"][k] for k in ("image", "appearances")} if "logo" in s else None) == sent["logo"]
          and ({**{k: v for k, v in spoken.items() if k != "together"}, "languages": [{k: r[k] for k in ("language", "voice")} for r in spoken["languages"]]} if spoken else None) == sent["voice"])
    return d


def _hd(d):
    """The high-definition voices the server offers: for some languages a female and a male one."""
    return type(d) is dict and all(_language(c) and type(v) is list and len(v) == 2 and all(type(n) is str and _VOICE.fullmatch(n) and ":" in n for n in v) for c, v in d.items())


def _tones(d):
    return type(d) is dict and all(_language(c) and type(v) is list and v and all(type(t) is str and t in TONES for t in v) and len(set(v)) == len(v) for c, v in d.items())


# 5.5 (R220, R242, R188, R205): parts that Studio shows only when the API says that it has them, and only when this gateway passes them on too
SHOWN = ("segments", "work", "amounts", "keys")


def only_open(d, open_here):
    return {k: v for k, v in d.items() if k not in SHOWN or k in open_here}


def read(name, d):
    if name == "lv-services":
        return _services(d)
    if name == "lv-version-list":
        _need(set(d) - {"hd_voices", "one_file", "prices", "tones", "safety", *SHOWN} == {"versions", "money", "as_of"} and _hd(d.get("hd_voices", {})) and d.get("one_file", True) is True and _tones(d.get("tones", {})) and d.get("safety", True) is True and all(d.get(k, True) is True for k in SHOWN) and ("prices" not in d or (type(d["prices"]) is dict and set(d["prices"]) == {"film"} and _whole(d["prices"]["film"]))) and _time(d["as_of"]) and type(d["versions"]) is list and len(d["versions"]) <= 200)
        _money(d["money"])
        for v in d["versions"]:
            _version(v)
        _need(len({v["version_id"] for v in d["versions"]}) == len(d["versions"]))
        return d
    if name == "lv-version-read":
        return _version(d)
    if name == "lv-version-words":
        w = d.get("words")
        _need(set(d) == {"version_id", "words"} and bool(canonical_uuid(d["version_id"])) and type(w) is dict)
        _need((w.get("task") == "translate" and set(w) == {"task", "lines"} and type(w["lines"]) is dict and w["lines"]
               and all(_language(k) and type(v) is list and 1 <= len(v) <= 200 and all(map(_text, v)) for k, v in w["lines"].items()))
              or (w.get("task") == "shorten" and set(w) == {"task", "line"} and (w["line"] is None or _text(w["line"])))
              or (w.get("task") == "describe" and set(w) == {"task", "name", "about"} and (w["name"] is None) == (w["about"] is None)
                  and all(v is None or (_text(v, 160) and v.isprintable()) for v in (w["name"], w["about"])))
              or (w.get("task") == "logo" and set(w) == {"task", "appearances"} and (w["appearances"] is None or _appearances(w["appearances"]))))
        return d
    if name == "lv-version-captions":
        _need(set(d) == {"version_id", "captions"} and bool(canonical_uuid(d["version_id"])) and type(d["captions"]) is list and len(d["captions"]) <= len(LANGUAGES))
        for c in d["captions"]:
            _need(type(c) is dict and set(c) == {"language", "vtt", "srt"} and _language(c["language"]) and _text(c["vtt"], 200_000) and c["vtt"].startswith("WEBVTT\n") and _text(c["srt"], 200_000))
        return d
    _need(name == "lv-version-stills" and set(d) == {"version_id", "stills"} and bool(canonical_uuid(d["version_id"])) and type(d["stills"]) is list and 1 <= len(d["stills"]) <= MAX_APPEARANCES)
    for s in d["stills"]:
        _need(type(s) is dict and set(s) == {"name", "jpeg"} and type(s["name"]) is str and re.fullmatch(r"still-(?:[1-9]|1[0-2])\.jpg", s["name"]) and type(s["jpeg"]) is str)
        _need(base64.b64decode(s["jpeg"], validate=True)[:3] == b"\xff\xd8\xff")
    return d
