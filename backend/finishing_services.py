"""Release 5.4 part 3: the three Azure services the finishing job may call, with its own identity and no keys.

Every call is made at most once in a run, and only while the run's meter has room for it: the meter starts with
exactly what the approved settings were priced for. The run was paid before the first call (``film_versions.claim``),
so a lost answer is already counted. No text, address or token is logged or put into an error.
"""
import json
import threading
import time
from xml.sax.saxutils import escape, quoteattr

import film_versions as fv
import film_voice as voice
from finishing_media import MediaRefused

SCOPE = "https://cognitiveservices.azure.com/.default"
ARM = "https://management.azure.com"
CALL_SECONDS = 60                                             # the longest one call may take, answer included
MAX_SPEECH = voice.RATE * 2 * 120                              # two minutes for one sentence
MAX_JSON = 2 * 1024 * 1024
TEXTS_AT_ONCE, CHARS_AT_ONCE = 50, 10_000


class ServiceDown(RuntimeError):
    """No usable answer now. The run ends; another run was reserved from the start or the version fails."""


class Meter:
    """``ends``: every call is over by then. None starts with less than a whole call's time left."""

    def __init__(self, *, ends=float("inf"), clock=time.monotonic, **units):
        self.left, self.ends, self.clock = units, ends, clock

    def in_time(self):
        if self.clock() + CALL_SECONDS > self.ends:
            raise MediaRefused("took_too_long")

    def take(self, kind, units):
        """The last step before a call: nothing slow may come between the two."""
        self.in_time()
        if type(units) is not int or units <= 0 or units > self.left.get(kind, 0):
            raise MediaRefused("over_the_approved_amount")
        self.left[kind] -= units


def settings(env):
    out = fv.services(env)
    if out is None:
        raise ValueError("a service address or version is missing or not valid")
    return out


def post_once(url, *, headers, body, limit, seconds=CALL_SECONDS):
    """(status, at most ``limit`` bytes), or an error after ``seconds`` in all, however slowly an answer arrives. No
    redirect, no proxy from the environment, no retry. ``body`` None reads."""
    import requests
    got = []

    def call():
        try:
            with requests.Session() as s:
                s.trust_env = False
                with s.request("GET" if body is None else "POST", url, data=body, headers=headers, timeout=(10, seconds), allow_redirects=False, stream=True) as r:
                    got.append((r.status_code, r.raw.read(limit + 1, decode_content=True)))
        except Exception:                                       # the caller only learns that there is no answer
            pass
    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(seconds)
    if not got:
        raise TimeoutError
    return got[0]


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
        token, tag = self.token(SCOPE), quoteattr(name[:5])
        body = f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang={tag}><voice name={quoteattr(name)}>{escape(words)}</voice></speak>".encode()
        self.meter.take("speech", voice.billed(words))
        data = self._call(self.env["STUDIO_SPEECH_URL"], {"Authorization": f"Bearer aad#{self.env['STUDIO_SPEECH_RESOURCE']}#{token}",
                                                          "Content-Type": "application/ssml+xml", "X-Microsoft-OutputFormat": "raw-48khz-16bit-mono-pcm"},
                          body, MAX_SPEECH, "speech_refused")
        if len(data) < voice.RATE // 10 or len(data) % 2:       # under 50 ms, or half a sample
            raise MediaRefused("speech_refused")
        return data

    def translate(self, texts, source, target):
        """The same texts in another language, in order."""
        out, batch = [], []

        def send():
            token = self.token(SCOPE)
            self.meter.take("translate", sum(map(voice.units16, batch)))
            data = self._call(f"{self.env['STUDIO_TRANSLATOR_HOST']}/translator/text/v3.0/translate?api-version=3.0&from={voice.LANGUAGES[source][0]}&to={voice.LANGUAGES[target][0]}",
                              {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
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
            if batch and (len(batch) == TEXTS_AT_ONCE or sum(map(voice.units16, batch)) + voice.units16(text) > CHARS_AT_ONCE):
                send()
            batch.append(text)
        send()
        return out

    def _prove_model(self):
        """The deployment is still the approved model, version and kind, and cannot change by itself. Read from Azure right
        before the paid call; reading it costs nothing."""
        name, version, kind = self.env["STUDIO_MODEL_VERSION"].split("/")
        token = self.token(ARM + "/.default")
        self.meter.in_time()
        data = self._call(f"{ARM}{self.env['STUDIO_MODEL_RESOURCE']}/deployments/{self.env['STUDIO_MODEL_NAME']}?api-version=2024-10-01",
                          {"Authorization": f"Bearer {token}"}, None, MAX_JSON, "services_changed")
        try:
            doc = json.loads(data)
            p = doc["properties"]
            same = (p["model"]["name"], p["model"]["version"], doc["sku"]["name"], p["versionUpgradeOption"], p["provisioningState"]) \
                == (name, version, kind, "NoAutoUpgrade", "Succeeded")
        except (ValueError, KeyError, TypeError):
            same = False
        if not same:
            raise MediaRefused("services_changed")

    def ask(self, rules, given, schema, *, most):
        """One JSON answer in exactly ``schema``. What the owner wrote is data in it, never an instruction."""
        self._prove_model()
        token = self.token(SCOPE)
        self.meter.take("model_in", len((rules + given).encode()) + len(json.dumps(schema)) + 100)        # never fewer than its tokens
        self.meter.take("model_out", most)
        body = {"model": self.env["STUDIO_MODEL_NAME"], "store": False, "max_completion_tokens": most,
                "messages": [{"role": "system", "content": rules}, {"role": "user", "content": given}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
        data = self._call(self.env["STUDIO_MODEL_HOST"] + "/openai/v1/chat/completions",
                          {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json.dumps(body).encode(), MAX_JSON, "model_refused")
        try:
            choice = json.loads(data)["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError
            answer = json.loads(choice["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError):
            raise MediaRefused("model_refused") from None
        return answer
