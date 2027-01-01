"""Release 5.4 part 3: the three Azure services the finishing job may call, with its own identity and no keys.

Every call is made at most once in a run, and only while the run's meter has room for it: the meter starts with
exactly what the approved settings were priced for. The run was paid before the first call (``film_versions.claim``),
so a lost answer is already counted. No text, address or token is logged or put into an error.
"""
import http.client
import json
import socket
import ssl
import time
from urllib.parse import urlsplit
from xml.sax.saxutils import quoteattr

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

    def __init__(self, *, ends=float("inf"), clock=time.monotonic, before=lambda: None, **units):
        self.left, self.ends, self.clock, self.before = units, ends, clock, before

    def in_time(self):
        if self.clock() + CALL_SECONDS > self.ends:
            raise MediaRefused("took_too_long")

    def take(self, kind, units):
        """The last step before a call: nothing slow may come between the two. ``before`` raises after the owner's Stop."""
        self.before()
        self.in_time()
        if type(units) is not int or units <= 0 or units > self.left.get(kind, 0):
            raise MediaRefused("over_the_approved_amount")
        self.left[kind] -= units


def settings(env):
    out = fv.services(env)
    if out is None:
        raise ValueError("a service address or version is missing or not valid")
    return out


class _Bound:
    """A socket whose every step has only the time that is left. Nothing runs beside it, so when the call returns or
    raises, its connection is closed and nothing of it goes on."""
    until = None

    def _left(self):
        if self.until is not None:
            left = self.until - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self.settimeout(left)

    def recv_into(self, *a, **k):
        self._left()
        return super().recv_into(*a, **k)

    def send(self, *a, **k):
        self._left()
        return super().send(*a, **k)

    def sendall(self, *a, **k):
        self._left()
        return super().sendall(*a, **k)


class _Tls(_Bound, ssl.SSLSocket):
    pass


class _Plain(_Bound, socket.socket):
    """Only for a synthetic service on this computer."""


def _tls():
    import certifi
    context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.sslsocket_class = _Tls
    return context


def post_once(url, *, headers, body, limit, seconds=CALL_SECONDS, before=lambda: None):
    """(status, at most ``limit`` bytes), or an error after ``seconds`` in all, however slowly an answer arrives. No
    redirect, no proxy, no retry. ``body`` None reads. ``before``: raises to give up, asked when the connection is ready and
    nothing but the request itself is left to send."""
    until, at = time.monotonic() + seconds, urlsplit(url)
    secure = at.scheme == "https"
    if not secure and at.hostname != "127.0.0.1":
        raise ValueError("https only")
    sock = socket.create_connection((at.hostname, at.port or 443), timeout=min(10, seconds))
    try:
        if secure:
            sock.settimeout(max(0.001, until - time.monotonic()))
            sock = _tls().wrap_socket(sock, server_hostname=at.hostname)
        else:
            sock = _Plain(fileno=sock.detach())
        sock.until = until
        conn = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(at.hostname, at.port)
        conn.sock = sock
        before()
        conn.request("GET" if body is None else "POST", at.path + ("?" + at.query if at.query else ""), body=body, headers=headers)
        with conn.getresponse() as r:
            data = b""
            while len(data) <= limit and (part := r.read(min(64 * 1024, limit + 1 - len(data)))):
                data += part
            return r.status, data
    finally:
        sock.close()


class Services:
    def __init__(self, env, token, meter, *, post=post_once):
        self.env, self.token, self.meter, self.post, self.proven = settings(env), token, meter, post, set()

    def _call(self, url, headers, body, limit, refused):
        given_up = []

        def before():
            try:
                self.meter.before()
            except Exception as stopped:                        # said as it is, not as a service that is down
                given_up.append(stopped)
                raise
        try:
            status, data = self.post(url, headers={"User-Agent": "video-render-finishing", **headers}, body=body, limit=limit,
                                     **({} if body is None else {"before": before}))
        except Exception:                                       # its type could carry an address
            if given_up:
                raise given_up[0] from None
            raise ServiceDown("service_unavailable") from None
        if status in (400, 404, 413, 415, 422):
            raise MediaRefused(refused)
        if status != 200 or len(data) > limit:
            raise ServiceDown("service_unavailable")
        return data

    def _read(self, path):
        """One resource as Azure itself describes it. Reading it costs nothing."""
        token = self.token(ARM + "/.default")
        self.meter.in_time()
        data = self._call(f"{ARM}{path}?api-version=2024-10-01", {"Authorization": f"Bearer {token}"}, None, MAX_JSON, "services_changed")
        try:
            return json.loads(data)
        except ValueError:
            raise MediaRefused("services_changed") from None

    def _prove(self, resource, address, kind):
        """Once a run and account, before its first paid call: the approved account is the one behind the address that is
        called, in the approved region and SKU. The first part of the address belongs to one account in all of Azure."""
        if resource in self.proven:
            return
        doc, (sku, region) = self._read(self.env[resource]), kind
        try:
            p, name = doc["properties"], urlsplit(self.env[address]).hostname.split(".")[0]
            same = (doc["id"].lower() == self.env[resource].lower() and doc["sku"]["name"] == sku and doc["location"].lower().replace(" ", "") == region
                    and p["customSubDomainName"].lower() == name and urlsplit(p["endpoint"]).hostname.split(".")[0].lower() == name and p["provisioningState"] == "Succeeded")
        except (KeyError, TypeError, AttributeError):
            same = False
        if not same:
            raise MediaRefused("services_changed")
        self.proven.add(resource)

    def speak(self, words, language, name, tone=None):
        """One sentence as 48 kHz 16-bit mono samples."""
        if not voice.known_voice(language, name):
            raise MediaRefused("speech_refused")
        self._prove("STUDIO_SPEECH_RESOURCE", "STUDIO_SPEECH_URL", self.env["STUDIO_SPEECH_SKU"].split("/"))
        token, tag, style = self.token(SCOPE), quoteattr(name[:5]), voice.styled(language, name, tone)
        more = "" if style is None else " xmlns:mstts='https://www.w3.org/2001/mstts'"
        body = f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis'{more} xml:lang={tag}><voice name={quoteattr(name)}>{voice.spoken_as(words, style)}</voice></speak>".encode()
        self.meter.take(voice.unit(name), voice.to_pay(words, style))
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
            self._prove("STUDIO_TRANSLATOR_RESOURCE", "STUDIO_TRANSLATOR_HOST", self.env["STUDIO_TRANSLATOR_SKU"].split("/"))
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
        """The account behind the address, and in it the deployment: still the approved model, version and kind, and one that
        cannot change by itself."""
        name, version, kind = self.env["STUDIO_MODEL_VERSION"].split("/")
        self._prove("STUDIO_MODEL_RESOURCE", "STUDIO_MODEL_HOST", self.env["STUDIO_MODEL_SKU"].split("/"))
        doc = self._read(f"{self.env['STUDIO_MODEL_RESOURCE']}/deployments/{self.env['STUDIO_MODEL_NAME']}")
        try:
            p = doc["properties"]
            same = (p["model"]["name"], p["model"]["version"], doc["sku"]["name"], p["versionUpgradeOption"], p["provisioningState"]) \
                == (name, version, kind, "NoAutoUpgrade", "Succeeded")
        except (KeyError, TypeError):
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
