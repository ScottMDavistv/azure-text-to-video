"""Release 5.4 part 3: the voice-over's text, voices, timing and captions (design sections 6.1 to 6.3).

The owner's own words are never translated in their own language and never changed anywhere: every text that is
spoken is the text the owner approved, stored once under its SHA-256. Timing is counted in samples of the real
speech. Nothing here calls a service, and nothing logs a text.
"""
import json
import re
from hashlib import sha256
from unicodedata import combining
from xml.sax.saxutils import escape

RATE, FPS = 48_000, 24
MAX_SCRIPT, MAX_LINES, MAX_SENTENCE, MAX_ALL = 20_000, 200, 900, 120_000
FASTEST = 1.08
LEAD, GAP, PAUSE = RATE // 5, RATE // 4, RATE // 10        # before a shot's first word, between lines, the shortest between sentences
BREATH = RATE * 7 // 20                                    # between sentences where there is room for it
SPARE = RATE // 100
HEAD, TAIL = RATE // 25, RATE // 8                         # the silence that stays before and after each sentence (finishing_sound.trimmed)
# language: (its name for the translator, voices that Azure offers ready-made, the first one by default)
LANGUAGES = {
    "en": ("en", ("en-US-JennyNeural", "en-US-GuyNeural")), "fr": ("fr", ("fr-FR-DeniseNeural", "fr-FR-HenriNeural")),
    "de": ("de", ("de-DE-KatjaNeural", "de-DE-ConradNeural")), "it": ("it", ("it-IT-ElsaNeural", "it-IT-DiegoNeural")),
    "uk": ("uk", ("uk-UA-PolinaNeural", "uk-UA-OstapNeural")), "sv": ("sv", ("sv-SE-SofieNeural", "sv-SE-MattiasNeural")),
    "ja": ("ja", ("ja-JP-NanamiNeural", "ja-JP-KeitaNeural")), "zh": ("zh-Hans", ("zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural")),
    "ko": ("ko", ("ko-KR-SunHiNeural", "ko-KR-InJoonNeural")), "ar": ("ar", ("ar-EG-SalmaNeural", "ar-EG-ShakirNeural")),
    "es": ("es", ("es-ES-ElviraNeural", "es-ES-AlvaroNeural"))}
# 5.5 (R256): Azure's high-definition voices, female and male, where our account has released ones (its own list, Dec 31, 2026).
# Arabic has only a preview in another dialect, Ukrainian and Swedish have none: they keep the voices above.
HD = {code: tuple(f"{v}:DragonHDLatestNeural" for v in names) for code, names in {
    "en": ("en-US-Ava", "en-US-Andrew"), "fr": ("fr-FR-Vivienne", "fr-FR-Remy"), "de": ("de-DE-Seraphina", "de-DE-Florian"), "it": ("it-IT-Isabella", "it-IT-Alessio"),
    "ja": ("ja-JP-Nanami", "ja-JP-Masaru"), "zh": ("zh-CN-Xiaochen", "zh-CN-Yunfan"), "ko": ("ko-KR-SunHi", "ko-KR-Hyunsu"), "es": ("es-ES-Ximena", "es-ES-Tristan")}.items()}
# 5.5 (R256): a tone is one fixed Azure style, only for high-definition voices in a language where it was heard and accepted.
# tone: (the style, how much longer the same words take). Measured in 5.5-T2 and 5.5-T3; ADMIN heard and accepted all three on January 1, 2027.
TONES = {"calm": ("calm", 1.5), "warm": ("friendly", 1.1), "lively": ("cheerful", 1.0)}
TONED = frozenset({"en"})
# spoken characters in a second at a calm pace; only for the estimate before payment
PACE = {"en": 14, "fr": 15, "de": 14, "it": 15, "uk": 13, "sv": 14, "ja": 7, "zh": 4.5, "ko": 6.5, "ar": 12, "es": 15}
_WIDE = {"ja", "zh"}                                        # written without spaces
SHA = re.compile(r"[0-9a-f]{64}")


class VoiceRefused(Exception):
    """A fixed code, and the line it is about."""

    def __init__(self, code, **where):
        super().__init__(code)
        self.where = where


def _need(ok, code, **where):
    if not ok:
        raise VoiceRefused(code, **where)


# ------------------------------------------------------------------------------- the script
def parse(script):
    """[{"shot": number or None, "text": ...}] from pasted text or a .txt file. "Shot 3:" at the start of a line ties
    what follows to that shot. Blank lines separate the rest."""
    _need(type(script) is str and script.strip() and len(script) <= MAX_SCRIPT, "script_invalid")
    lines, shot, held = [], None, []

    def close():
        text = clean(" ".join(held))
        if text:
            lines.append({"shot": shot, "text": text})
        elif shot is not None and held:
            raise VoiceRefused("shot_without_text", shot=shot)
        held.clear()
    for raw in script.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").split("\n"):
        marked = re.match(r"\s*shot\s+(\d{1,3})\s*:(.*)", raw, re.IGNORECASE)
        if marked:
            close()
            shot, held = int(marked[1]), [marked[2] or " "]
            _need(shot not in {x["shot"] for x in lines}, "shot_repeated", shot=shot)
        elif raw.strip():
            held.append(raw.strip())
        elif held:
            close()
            shot = None
    close()
    _need(1 <= len(lines) <= MAX_LINES, "script_invalid")
    return lines


def clean(text):
    """One line of plain words: no control characters, single spaces."""
    _need(type(text) is str, "script_invalid")
    return " ".join("".join(" " if ord(c) < 32 or 0x7F <= ord(c) < 0xA0 or c in "\u2028\u2029" else c for c in text).split())


def checked_script(doc):
    """The whole approved text, exactly as it will be spoken: {"source", "lines": [{"shot", "text": {language: words}}]}."""
    _need(type(doc) is dict and set(doc) == {"source", "lines"} and doc["source"] in LANGUAGES and type(doc["lines"]) is list and 1 <= len(doc["lines"]) <= MAX_LINES, "script_invalid")
    languages, last, total = None, 0, 0
    for n, line in enumerate(doc["lines"], 1):
        _need(type(line) is dict and set(line) == {"shot", "text"} and type(line["text"]) is dict and doc["source"] in line["text"], "script_invalid", line=n)
        languages = languages or set(line["text"])
        _need(set(line["text"]) == languages <= set(LANGUAGES), "translation_missing", line=n)
        shot = line["shot"]
        _need(shot is None or (type(shot) is int and 1 <= shot <= 999), "shot_unknown", line=n)
        if shot is not None:
            _need(shot > last, "shot_repeated" if shot == last else "shots_out_of_order", line=n)
            last = shot
        for words in line["text"].values():
            _need(type(words) is str and words and words == clean(words), "script_invalid", line=n)
            total += len(words)
            _need(all(len(s) <= MAX_SENTENCE for s in sentences(words)), "sentence_too_long", line=n)
    for code in languages:
        _need(sum(len(x["text"][code]) for x in doc["lines"]) <= MAX_SCRIPT * 2, "script_too_long")
    _need(total <= MAX_ALL, "script_too_long")
    return doc


def pack(doc):
    """The bytes that are kept, and their name."""
    data = json.dumps({"schema": "voice-script-v1", **checked_script(doc)}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return data, sha256(data).hexdigest()


def unpack(data, name):
    _need(sha256(data).hexdigest() == name, "script_changed")
    doc = json.loads(data)
    _need(doc.pop("schema", None) == "voice-script-v1", "script_changed")
    return checked_script(doc)


def blob_key(project, name):
    return f"scripts/{project}/{name}.json"


_END = re.compile(r"(?<=[.!?…])[\"'”’»)\]]*\s+|(?<=[。！？])[」』”）]*|(?<=[؟])\s+")


def sentences(text):
    """The parts that are spoken and measured one by one. Joined again they are the text, apart from spaces."""
    out, at = [], 0
    for m in _END.finditer(text):
        part = text[at:m.end()].strip()
        # "Dr. Smith", "3.5" and "A. Jones" go on: the next word starts small or the part is one short word
        if part and (len(part) > 4 or part[-1] in "。！？") and text[m.end():m.end() + 1] and not text[m.end()].islower():
            out.append(part)
            at = m.end()
    rest = text[at:].strip()
    return out + [rest] if rest else out


def units16(text):
    """Characters as Translator counts them: a character outside the first plane is two."""
    return sum(1 + (ord(c) > 0xFFFF) for c in text)


def billed(text):
    """Characters as Azure Speech counts them, never fewer: exactly what is sent between the voice tags (an "&" is sent as
    five), East Asian characters twice, and one outside the first plane as two of those."""
    return sum(4 if ord(c) > 0xFFFF else 2 if ord(c) >= 0x1100 and not 0x1E00 <= ord(c) <= 0x2BFF else 1 for c in escape(text))


# ------------------------------------------------------------------------------- settings
def known_voice(language, name):
    return type(name) is str and name in LANGUAGES[language][1] + HD.get(language, ())


def unit(name):
    """What a voice is paid as: the high-definition ones have a price of their own."""
    return "speech_hd" if ":" in name else "speech"


def styled(language, name, tone):
    """The Azure style for this voice, or None: it speaks as it always does."""
    return TONES[tone][0] if tone is not None and language in TONED and ":" in name else None


def spoken_as(words, style=None):
    """What stands between the voice tags."""
    return escape(words) if style is None else f"<mstts:express-as style='{style}'>{escape(words)}</mstts:express-as>"


def to_pay(words, style=None):
    """The characters to pay: a tag inside the voice tags counts like any other character."""
    return billed(words) + len(spoken_as("", style))


def units(spoken):
    """The characters to pay, for each price."""
    out = {}
    for row in spoken["languages"]:
        out[unit(row["voice"])] = out.get(unit(row["voice"]), 0) + row["billed"]
    return out


def back_to_english(spoken, script):
    """5.5 (R194): the languages that Azure's content check was not made for, with the lines that are also checked in an
    English translation before anything is spoken: {language: [line]}. Only while the check is on."""
    from content_safety import LESS_SURE
    codes = {r["language"] for r in spoken["languages"]} | {script["source"]}
    return {c: [x["text"][c] for x in script["lines"]] for c in sorted(codes & LESS_SURE)}


def all_units(spoken, script, *, safety):
    """What one run may pay for: the speech and, with the content check on, those translations."""
    out, back = units(spoken), sum(units16(t) for lines in back_to_english(spoken, script).values() for t in lines) if safety else 0
    return {**out, "translate": back} if back else out


def checked(doc, script, shots):
    """The voice part of a version's settings with everything the server knows added. ``doc``: {"script", "languages":
    [{"language", "voice"}], "scene_percent", "captions"}. 5.5 (R243): "together": true asks for the one file with every
    language as well; what was approved before has no such key and stays as it is."""
    _need(type(doc) is dict and (doc.get("tone") in TONES if "tone" in doc else True) and set(doc) - {"together", "tone"} == {"script", "languages", "scene_percent", "captions"} and doc.get("together", True) is True and type(doc["captions"]) is bool
          and type(doc["scene_percent"]) is int and 0 <= doc["scene_percent"] <= 100 and type(doc["languages"]) is list and 1 <= len(doc["languages"]) <= len(LANGUAGES),
          "voice_settings_invalid")
    known, out = set(script["lines"][0]["text"]), []
    for row in doc["languages"]:
        _need(type(row) is dict and set(row) == {"language", "voice"} and row["language"] in LANGUAGES and known_voice(row["language"], row["voice"]), "voice_settings_invalid")
        _need(row["language"] in known, "translation_missing")
        out.append({**row, "billed": sum(to_pay(s, styled(row["language"], row["voice"], doc.get("tone"))) for x in script["lines"] for s in sentences(x["text"][row["language"]]))})
    _need(len({r["language"] for r in out}) == len(out), "voice_settings_invalid")
    _need("tone" not in doc or any(styled(r["language"], r["voice"], doc["tone"]) for r in out), "voice_settings_invalid")      # never one that nobody would hear
    for n, line in enumerate(script["lines"], 1):
        _need(line["shot"] is None or line["shot"] <= len(shots), "shot_unknown", line=n)
    return {**doc, "languages": out}


def windows(script, shots):
    """For every line: (earliest start, latest end) in samples. A marked line stays inside its shot; the others may run
    until the next marked line's shot starts, or the film ends."""
    edges = [0]
    for s in shots:
        edges.append(edges[-1] + s * RATE)
    out, limit = [], edges[-1]
    for line in reversed(script["lines"]):
        if line["shot"] is None:
            out.append((0, limit))
        else:
            out.append((edges[line["shot"] - 1], min(limit, edges[line["shot"]])))
            limit = edges[line["shot"] - 1]
    return out[::-1]


def lay(script, shots, lengths, faster=None):
    """One line after the other, each after the end of the one before: ([[(start, samples)]], [speed], [{"line",
    "over_ms"}] for every line that does not fit). ``lengths``: the measured samples of each sentence.
    ``faster(n, speed)`` speaks line n again at that speed and gives its new measured lengths; they alone decide where it
    ends; None: it cannot be spoken faster. Nothing is ever cut: what is still too long is in the last list.
    Whether a line fits is decided with the shortest pauses between its sentences. A line with a shot of its own then
    gets longer ones, as far as its room goes; nobody else's time is used for them."""
    at, out, speeds, bad = 0, [], [], []
    marked = [x["shot"] is not None for x in script["lines"]] + [True]
    for n, ((low, high), parts) in enumerate(zip(windows(script, shots), lengths, strict=True), 1):
        start = max(low + LEAD, at + GAP if out else 0)
        room, need, speed, pause = high - start, sum(parts) + PAUSE * (len(parts) - 1), 1.0, PAUSE
        over = need / FASTEST - max(room, 0)
        if need > room and over <= 0:
            # a little more than needed, so that rounding in the sound tool does not decide
            speed = min(FASTEST, need / max(1, room - SPARE * len(parts)) if room > SPARE * len(parts) else FASTEST)
            sooner = faster(n, speed) if faster else [int(size / speed) for size in parts]
            if sooner is None:
                over, speed = need - room, 1.0
            else:
                parts, pause = sooner, int(PAUSE / speed)
                over = sum(parts) + pause * (len(parts) - 1) - room
        elif need <= room:
            over = 0
            if len(parts) > 1 and marked[n - 1] and marked[n]:
                pause = min(BREATH, PAUSE + (room - need) // (len(parts) - 1))
        if over > 0:
            bad.append({"line": n, "over_ms": max(1, round(over * 1000 / RATE))})
        speeds.append(speed)
        row = []
        for size in parts:
            row.append((start, size))
            start += size + pause
        out.append(row)
        at = min(high, row[-1][0] + row[-1][1])                # a line that is refused anyway takes no more than its room
    return out, speeds, bad


def summary(language, bad):
    """One language's lines that do not fit: how many, and the first twenty. No language is ever left out."""
    return {"language": language, "count": len(bad), "lines": [{k: r[k] for k in ("line", "over_ms")} for r in bad[:20]]}


def place(script, shots, lengths, faster=None):
    out, speeds, bad = lay(script, shots, lengths, faster)
    _need(not bad, "line_too_long", **(bad[0] if bad else {}))
    return out, speeds


def slower(spoken, language):
    """How much longer the chosen tone makes this language."""
    tone, name = spoken.get("tone"), next(r["voice"] for r in spoken["languages"] if r["language"] == language)
    return TONES[tone][1] if styled(language, name, tone) else 1.0


def estimate(script, shots, language, longer=1.0):
    """Before any payment: every line that will probably not fit, from the language's usual pace, by the same rules as
    the real speech. ``longer``: for a tone that speaks more slowly. The breath that stays around every sentence counts too."""
    lengths = [[HEAD + TAIL + int(len(s) / PACE[language] * longer * RATE) for s in sentences(x["text"][language])] for x in script["lines"]]
    return lay(script, shots, lengths)[2]


# 5.5 (R243): what one run takes, on the safe side. Speech: a start for every sentence and half of its own length.
# Pictures: measured with FFmpeg on 2 CPU. Both are measured again at the install with the real voices.
_A_SENTENCE, _A_SPOKEN_SECOND = 1.5, 0.5
_A_LANGUAGE, _LOGO, _ONE_FILE = 0.25, 1.4, 0.03            # for each second of film; measured Dec 31, 2026: 0.20, 1.25, 0.01
_PROOF, _A_CHECK, _A_NOTE = 20, 0.15, 0.2                  # the accounts read before the first payment; a text checked, eight at a time; the notes around a sentence


def run_seconds(script, languages, seconds, logo, *, longer=lambda code: 1.0, safety=False):
    """How long one run probably takes that speaks every language, makes their films and the one file. ``longer``: how much slower
    a language's tone speaks. ``safety``: the lines that are also translated into English and checked before the first word.
    An estimate on the safe side, no promise: a run that takes longer is stopped and keeps what was finished."""
    said = [(s, PACE[c] / longer(c)) for c in languages for x in script["lines"] for s in sentences(x["text"][c])]
    speech = sum(_A_SENTENCE + _A_NOTE + _A_SPOKEN_SECOND * len(s) / pace for s, pace in said)
    back = back_to_english({"languages": [{"language": c} for c in languages]}, script) if safety else {}
    speech += sum(5 + 2 * _A_CHECK * len(lines) for lines in back.values())
    return 30 + _PROOF + speech + seconds * (len(languages) * (_A_LANGUAGE + _ONE_FILE) + _LOGO * logo)


# ------------------------------------------------------------------------------- captions
def _wrap(text, wide):
    """Pieces of at most two lines each."""
    limit = 18 if wide else 42
    if wide:
        rows, rest = [], text
        while rest:
            cut = min(limit, len(rest))
            while cut < len(rest) and cut < limit + 2 and rest[cut] in "、。，．！？）」』】ー…,.!?)":     # never starts a line
                cut += 1
            while cut < len(rest) and (combining(rest[cut]) or rest[cut] in "\u200d\ufe0e\ufe0f" or rest[cut - 1] == "\u200d" or 0x1F3FB <= ord(rest[cut]) <= 0x1F3FF
                                       or 0xE0100 <= ord(rest[cut]) <= 0xE01EF or 0x1160 <= ord(rest[cut]) <= 0x11FF):
                cut += 1                                    # never inside one written character
            rows.append(rest[:cut])
            rest = rest[cut:]
    else:
        rows = [""]
        for word in text.split(" "):
            if rows[-1] and len(rows[-1]) + 1 + len(word) > limit:
                rows.append("")
            rows[-1] += (" " if rows[-1] else "") + word
    return ["\n".join(rows[i:i + 2]) for i in range(0, len(rows), 2)]


def cues(script, language, placed):
    """[(start ms, end ms, text)] from the approved words and the real sentence times."""
    out = []
    for line, row in zip(script["lines"], placed, strict=True):
        for words, (start, size) in zip(sentences(line["text"][language]), row, strict=True):
            pieces = _wrap(words, language in _WIDE)
            total, seen = sum(map(len, pieces)), 0
            for piece in pieces:
                a, seen = start + size * seen // total, seen + len(piece)
                out.append((a * 1000 // RATE, max(a * 1000 // RATE + 1, (start + size * seen // total) * 1000 // RATE), piece))
    return out


def _clock(ms, mark):
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{mark}{ms % 1000:03d}"


def vtt(rows):
    safe = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")          # noqa: E731
    return "WEBVTT\n\n" + "\n".join(f"{_clock(a, '.')} --> {_clock(b, '.')}\n{safe(t)}\n" for a, b, t in rows)


def srt(rows):
    return "\n".join(f"{n}\n{_clock(a, ',')} --> {_clock(b, ',')}\n{t}\n" for n, (a, b, t) in enumerate(rows, 1))
