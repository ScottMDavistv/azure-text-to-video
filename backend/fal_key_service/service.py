"""R206, R207, R208: the key service. It takes one encrypted Fal key for one permit, writes it into the vault as a new
version, and forgets it. Small, private, with its own identity, and used by the Fal keys page only.

What it may do is fixed in three places that do not depend on each other:
- here: two calls to the vault, on four names that are written in the ledger's list (``ENTRIES``);
- in Azure: a role with two rights (add a version; change a version's attributes) on exactly these four entries. It has
  no right to read a value, to list, to delete, or on any other entry, so Azure refuses those whatever this code does;
- in the ledger: nothing is written without a permit that works once, for the one key that Fal's own list confirmed.

    POST /v1/open   {permit}                 -> {key}      a public key made for this permit, in memory only
    POST /v1/save   {permit, packet}         -> {state}    saved | refused | unclear
    POST /v1/tidy   {}                       -> {off}      switches off what the ledger names; safe at any time
    GET  /v1/who                             -> {may}      for the rollout's check: what this caller may ask for. It asks neither
                                                           the ledger nor the vault, so it can change nothing
    GET  /healthz

Two things let a caller in, and both are needed: its own managed identity, checked here for every address (fal_key_callers),
and the permit: 32 random bytes that ADMIN's new sign-in produced for this one key, known to the ledger only as a digest.
Without a permit that is still good, no key pair is even made.

An unclear write is never repeated here. It is reported, and the job that reads that entry looks for the mark.
Nothing of a key, a packet or a permit is ever logged, returned or put into an error.
"""
import base64
import json
import re
import threading
import time
from datetime import datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ledger_client import COMMITTED, REFUSED
from fal_key_callers import NotACaller, from_env as callers_from_env
from ledger_key_names import ENTRIES, PERMIT_RE, VERSION_RE, notice_line

KEY_LIFE_SECONDS = 300
MAX_OPEN = 4
MAX_BODY = 4096
MAX_KEY = 200                                        # RSA-3072 with OAEP and SHA-256 carries at most 318 bytes
FAL_KEY_RE = re.compile(r"[!-9;-~]{1,100}:[!-9;-~]{1,100}")
ALLOWED = frozenset(ENTRIES.values())


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class VaultRefused(Exception):
    """The vault said no: nothing was written."""


class VaultUnclear(Exception):
    """No clear answer: the version may exist."""


class KeyVault:
    """The only two calls, on the only four names."""

    def __init__(self, url, credential, client=None):
        if not re.fullmatch(r"https://[a-z][a-z0-9-]{1,22}[a-z0-9]\.vault\.azure\.net", url):
            raise ValueError("the vault's address")
        self.url = url
        if client is None:
            from azure.keyvault.secrets import SecretClient
            client = SecretClient(vault_url=url, credential=credential, verify_challenge_resource=True, retry_total=0,
                                  permit_redirects=False, logging_enable=False, connection_timeout=5, read_timeout=15)
        self._client = client

    # answers by which the vault itself says that it did nothing. 409 can mean that somebody else's write is under way, so it is not here
    SURE = frozenset((400, 401, 403, 404, 405, 413, 415, 429))

    def _call(self, fn):
        """Refused only when it is certain that nothing was written: one of these answers, in the vault's own words. The same number
        from something in between, or any other answer, is unclear, and the save stays held until the version is found or ADMIN ends it."""
        from azure.core.exceptions import HttpResponseError
        try:
            return fn()
        except HttpResponseError as exc:
            code = getattr(getattr(exc, "error", None), "code", None)
            if exc.status_code in self.SURE and type(code) is str and code:
                raise VaultRefused() from None
            raise VaultUnclear() from None
        except Exception:
            raise VaultUnclear() from None

    def add_version(self, entry, value, *, expires_on, mark):
        if entry not in ALLOWED:
            raise VaultRefused()
        got = self._call(lambda: self._client.set_secret(
            entry, value, enabled=True, expires_on=expires_on, content_type="fal-key", tags={"permit-mark": mark},
            logging_enable=False))
        version = got.properties.version
        if got.id != f"{self.url}/secrets/{entry}/{version}" or not VERSION_RE.fullmatch(version or ""):
            raise VaultUnclear()
        return version

    def switch_off(self, entry, version):
        if entry not in ALLOWED or not VERSION_RE.fullmatch(version):
            raise VaultRefused()
        got = self._call(lambda: self._client.update_secret_properties(entry, version, enabled=False, logging_enable=False))
        if got.version != version or got.enabled is not False:
            raise VaultUnclear()


def _text(value, limit):
    if type(value) is not str or not 1 <= len(value) <= limit:
        raise Refused("invalid_request")
    return value


class KeyService:
    def __init__(self, ledger, vault, *, log=print, clock=time.monotonic):
        self.ledger, self.vault, self.log, self.clock = ledger, vault, log, clock
        self._pairs, self._lock = {}, threading.Lock()

    def _permit(self, body, *more):
        if type(body) is not dict or set(body) != {"permit", *more}:
            raise Refused("invalid_request")
        if PERMIT_RE.fullmatch(_text(body["permit"], 64)) is None:
            raise Refused("invalid_request")
        return body["permit"]

    def _drop_old(self):
        now = self.clock()
        self._pairs = {k: v for k, v in self._pairs.items() if v[1] > now}

    def open(self, body):
        """A key pair for this permit. The private half exists only in this process, until it is used or five minutes pass."""
        permit = self._permit(body)
        got = self.ledger.read("key_permit", {"permit": permit})
        if got.kind != COMMITTED:
            raise Refused("key_permit_stale" if got.kind == REFUSED else "unavailable")
        private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        with self._lock:
            self._drop_old()
            if permit not in self._pairs and len(self._pairs) >= MAX_OPEN:
                raise Refused("busy")
            self._pairs[permit] = (private, self.clock() + KEY_LIFE_SECONDS)
        public = private.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return {"key": base64.b64encode(public).decode()}

    def _unpack(self, permit, packet):
        with self._lock:
            self._drop_old()
            pair = self._pairs.pop(permit, None)        # one packet for one pair, whatever it holds
        if pair is None:
            raise Refused("key_permit_stale")
        try:
            raw = pair[0].decrypt(base64.b64decode(packet, validate=True), padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=permit.encode()))
            key = raw.decode("ascii")
        except Exception:
            raise Refused("key_unreadable") from None
        if len(key) > MAX_KEY or FAL_KEY_RE.fullmatch(key) is None:
            raise Refused("key_unreadable")
        return key

    def save(self, body):
        permit = self._permit(body, "packet")
        key = self._unpack(permit, _text(body["packet"], 1024))
        try:
            used = self.ledger.command("use_key_permit", {
                "permit": permit, "key_id_fp": sha256(key.partition(":")[0].encode()).hexdigest()})
            if used.kind != COMMITTED:
                # not confirmed: the permit may be used up, but nothing was written, and nothing will be
                raise Refused(used.code if used.kind == REFUSED and used.code else "unavailable")
            if used.result["state"] != "write":
                raise Refused(used.result["reason"])
            entry = used.result["entry"]
            try:
                version = self.vault.add_version(entry, key, expires_on=datetime.fromisoformat(used.result["vaultExpiresAt"]),
                                                 mark=used.result["mark"])
            except VaultRefused:
                self.ledger.command("record_key_unclear", {"permit": permit, "refused": True})
                raise Refused("vault_refused") from None
            except VaultUnclear:
                self.ledger.command("record_key_unclear", {"permit": permit})
                self._tell()
                return {"state": "unclear"}
        finally:
            del key
        told = self.ledger.command("record_key_saved", {"permit": permit, "version": version})
        self._tell()
        # the version exists; if the ledger did not confirm, the job that reads the entry finds it by its mark
        return {"state": "saved" if told.kind == COMMITTED else "unclear"}

    def tidy(self, body=None):
        if body not in (None, {}):
            raise Refused("invalid_request")
        got = self.ledger.read("key_switch_off")
        if got.kind != COMMITTED:
            raise Refused("unavailable")
        off = 0
        for old in got.result["versions"]:
            # first the ledger holds Resume, then the vault is asked; without its clear yes nothing is switched off
            if self.ledger.command("key_switch_off_begin", {"purpose": old["purpose"], "version": old["version"]}).kind != COMMITTED:
                continue
            try:
                self.vault.switch_off(old["entry"], old["version"])
            except (VaultRefused, VaultUnclear):
                self._say("fal-key-still-on", old["entry"])      # switching off again later is harmless
                continue
            if self.ledger.command("record_key_switched", {"purpose": old["purpose"], "version": old["version"]}).kind == COMMITTED:
                off += 1
                self._say("fal-key-switched-off", old["entry"])
        return {"off": off}

    def _tell(self):
        """R212: the ledger wrote one lasting notice with the save. Said here at once; if this program stops before, the balance
        reader says it at its next run."""
        got = self.ledger.read("key_notices")
        for n in got.result["notices"] if got.kind == COMMITTED else ():
            self.log(notice_line(n), flush=True)
            self.ledger.command("record_key_notice", {"notice": n["notice"]})

    def _say(self, event, entry):
        purpose = next(p for p, e in ENTRIES.items() if e == entry)
        self.log(json.dumps({"event": event, "purpose": purpose}), flush=True)


def make_server(service, callers, address=("127.0.0.1", 8080)):
    """``address``: this computer alone, unless the image names its own (Dockerfile.keys). Python's own small server: no further package than those the jobs' image already pins. Private ingress in front."""

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version, timeout = "keys", "", 20
        routes = {"/v1/open": service.open, "/v1/save": service.save, "/v1/tidy": service.tidy}

        def log_message(self, *_):                       # no request line, no address, no error text
            pass

        def _reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response_only(status)
            for name, value in (("Content-Type", "application/json"), ("Content-Length", str(len(data))),
                                ("Cache-Control", "no-store"), ("Connection", "close")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        def send_error(self, code, message=None, explain=None):
            self._reply(code, {"code": "invalid_request"})

        def do_GET(self):
            if self.path == "/v1/who":
                try:
                    return self._reply(200, {"may": callers.check(self.path, self.headers.get_all("Authorization") or [])})
                except NotACaller:
                    return self._reply(403, {"code": "forbidden"})
            self._reply(*((200, {"ok": True}) if self.path == "/healthz" else (404, {"code": "not_found"})))

        def do_POST(self):
            fn, size = self.routes.get(self.path), self.headers.get_all("Content-Length") or []
            if fn is None:
                return self._reply(404, {"code": "not_found"})
            try:                                         # who is it? Before a byte of the body is read
                callers.check(self.path, self.headers.get_all("Authorization") or [])
            except NotACaller:
                return self._reply(403, {"code": "forbidden"})
            if len(size) != 1 or not re.fullmatch(r"[0-9]{1,6}", size[0]) or self.headers.get("Transfer-Encoding"):
                return self._reply(400, {"code": "invalid_request"})
            if int(size[0]) > MAX_BODY:
                return self._reply(413, {"code": "too_large"})
            try:
                done = (200, fn(json.loads(self.rfile.read(int(size[0])) or b"{}")))
            except Refused as refused:
                done = (503 if refused.code in ("unavailable", "busy") else 422, {"code": refused.code})
            except ValueError:
                done = (400, {"code": "invalid_request"})
            except Exception:                            # never the text of an error: it could hold what was sent
                done = (500, {"code": "internal"})
            self._reply(*done)

    server = ThreadingHTTPServer(address, Handler)
    server.daemon_threads = True
    return server


def from_env(env):
    """Every setting is required. Half set means: it does not start."""
    from ledger_identity import connect, managed_identity_credential
    if env.get("FAL_KEY_SERVICE") != "1":
        raise RuntimeError("the key service is switched off")
    vault = KeyVault(env["FAL_KEY_VAULT_URL"], managed_identity_credential(env["AZURE_CLIENT_ID"], env))
    return make_server(KeyService(connect(env), vault), callers_from_env(env), (env.get("FAL_KEY_SERVICE_ADDRESS", "127.0.0.1"), 8080))


if __name__ == "__main__":
    import os
    from_env(os.environ).serve_forever()
