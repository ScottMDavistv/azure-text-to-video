"""Release 5.4 part 3: the three Azure services the finishing job may call, with its own identity and no keys.

Every call is made at most once in a run, and only while the run's meter has room for it: the meter starts with
exactly what the approved settings were priced for. The run was paid before the first call (``film_versions.claim``),
so a lost answer is already counted. No text, address or token is logged or put into an error.
"""
import json
import re
import time
from xml.sax.saxutils import escape, quoteattr

import film_voice as voice
from finishing_media import MediaRefused

SCOPE = "https://cognitiveservices.azure.com/.default"
SPEECH_URL = re.compile(r"https://[a-z0-9-]{2,64}\.cognitiveservices\.azure\.com/(?:tts/)?cognitiveservices/v1")
HOST = re.compile(r"https://[a-z0-9-]{2,64}\.(?:cognitiveservices|openai)\.azure\.com")
RESOURCE = re.compile(r"/subscriptions/[0-9a-f-]{36}/resourceGroups/[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.CognitiveServices/accounts/[A-Za-z0-9-]{2,64}")
MODEL = re.compile(r"[A-Za-z0-9._-]{1,64}")
MAX_SPEECH = voice.RATE * 2 * 120                              # two minutes for one sentence
MAX_JSON = 2 * 1024 * 1024
TEXTS_AT_ONCE, CHARS_AT_ONCE = 50, 10_000


class ServiceDown(RuntimeError):
    """No usable answer now. The run ends; another run was reserved from the start or the version fails."""


class Meter:
    """``ends``: no call starts later, so every call is over long before the run's lease is."""

    def __init__(self, *, ends=float("inf"), clock=time.monotonic, **units):
        self.left, self.ends, self.clock = units, ends, clock

    def take(self, kind, units):
        if self.clock() >= self.ends:
            raise MediaRefused("took_too_long")
        if type(units) is not int or units <= 0 or units > self.left.get(kind, 0):
            raise MediaRefused("over_the_approved_amount")
        self.left[kind] -= units


def settings(env):
    out = {k: env.get(k, "") for k in ("STUDIO_SPEECH_URL", "STUDIO_SPEECH_RESOURCE", "STUDIO_TRANSLATOR_HOST", "STUDIO_MODEL_HOST", "STUDIO_MODEL_NAME")}
    if not (SPEECH_URL.fullmatch(out["STUDIO_SPEECH_URL"]) and RESOURCE.fullmatch(out["STUDIO_SPEECH_RESOURCE"]) and HOST.fullmatch(out["STUDIO_TRANSLATOR_HOST"])
            and HOST.fullmatch(out["STUDIO_MODEL_HOST"]) and MODEL.fullmatch(out["STUDIO_MODEL_NAME"])):
        raise ValueError("a service address is missing or not valid")
    return out


def post_once(url, *, headers, body, limit, timeout=60):
    """(status, at most ``limit`` bytes). No redirect, no proxy from the environment, no retry."""
    import requests
    with requests.Session() as s:
        s.trust_env = False
        with s.post(url, data=body, headers=headers, timeout=(10, timeout), allow_redirects=False, stream=True) as r:
            data = r.raw.read(limit + 1, decode_content=True)
            return r.status_code, data


class Services:
    def __init__(self, env, token, meter, *, post=post_once):
        self.env, self.token, self.meter, self.post = settings(env), token, meter, post

    def _call(self, url, headers, body, limit, refused):
        try:
            status, data = self.post(url, headers={"User-Agent": "video-render-finishing", **headers}, body=body, limit=limit)
        except Exception:                                       # its type could carry an address
            raise ServiceDown("service_unavailable") from None
        if status in (400, 404, 413, 415, 422):
            raise MediaRefused(refused)
        if status != 200 or len(data) > limit:
            raise ServiceDown("service_unavailable")
        return data

    def speak(self, words, language, name):
        """One sentence as 48 kHz 16-bit mono samples."""
        if name not in voice.LANGUAGES[language][1]:
            raise MediaRefused("speech_refused")
        self.meter.take("speech", voice.billed(words))
        tag = quoteattr(name[:5])
        body = f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang={tag}><voice name={quoteattr(name)}>{escape(words)}</voice></speak>".encode()
        data = self._call(self.env["STUDIO_SPEECH_URL"], {"Authorization": f"Bearer aad#{self.env['STUDIO_SPEECH_RESOURCE']}#{self.token(SCOPE)}",
                                                          "Content-Type": "application/ssml+xml", "X-Microsoft-OutputFormat": "raw-48khz-16bit-mono-pcm"},
                          body, MAX_SPEECH, "speech_refused")
        if len(data) < voice.RATE // 10 or len(data) % 2:       # under 50 ms, or half a sample
            raise MediaRefused("speech_refused")
        return data

    def translate(self, texts, source, target):
        """The same texts in another language, in order."""
        out, batch = [], []

        def send():
            self.meter.take("translate", sum(map(len, batch)))
            data = self._call(f"{self.env['STUDIO_TRANSLATOR_HOST']}/translator/text/v3.0/translate?api-version=3.0&from={voice.LANGUAGES[source][0]}&to={voice.LANGUAGES[target][0]}",
                              {"Authorization": f"Bearer {self.token(SCOPE)}", "Content-Type": "application/json; charset=UTF-8"},
                              json.dumps([{"Text": t} for t in batch], ensure_ascii=False).encode(), MAX_JSON, "translation_refused")
            try:
                got = [voice.clean(row["translations"][0]["text"]) for row in json.loads(data)]
            except (ValueError, KeyError, IndexError, TypeError, voice.VoiceRefused):
                raise MediaRefused("translation_refused") from None
            if len(got) != len(batch) or not all(got):
                raise MediaRefused("translation_refused")
            out.extend(got)
            batch.clear()
        for text in texts:
            if batch and (len(batch) == TEXTS_AT_ONCE or sum(map(len, batch)) + len(text) > CHARS_AT_ONCE):
                send()
            batch.append(text)
        send()
        return out

    def ask(self, rules, given, schema, *, most):
        """One JSON answer in exactly ``schema``. What the owner wrote is data in it, never an instruction."""
        self.meter.take("model_in", len((rules + given).encode()) + len(json.dumps(schema)) + 100)        # never fewer than its tokens
        self.meter.take("model_out", most)
        body = {"model": self.env["STUDIO_MODEL_NAME"], "store": False, "max_completion_tokens": most,
                "messages": [{"role": "system", "content": rules}, {"role": "user", "content": given}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
        data = self._call(self.env["STUDIO_MODEL_HOST"] + "/openai/v1/chat/completions",
                          {"Authorization": f"Bearer {self.token(SCOPE)}", "Content-Type": "application/json"}, json.dumps(body).encode(), MAX_JSON, "model_refused")
        try:
            choice = json.loads(data)["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError
            answer = json.loads(choice["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError):
            raise MediaRefused("model_refused") from None
        return answer
