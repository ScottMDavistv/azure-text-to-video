"""R206, R207, R208: one encrypted key, one permit, one write. The ledger behind it is the real one, in memory."""
import base64
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from hashlib import sha256

from fal_capacity_ledger import LedgerRefused
from fal_key_callers import NotACaller
from fal_key_service.service import KeyService, KeyVault, Refused, from_env, make_server
from ledger_client import COMMITTED, REFUSED, UNAVAILABLE, UNKNOWN
from ledger_key_names import ENTRIES, PURPOSES
from test_v55_key_versions import V, World

KEY = "11112222-3333-4444-5555-666677778888:0123456789abcdef-made-up"
FP = sha256(KEY.partition(":")[0].encode()).hexdigest()
URL = "https://kv-made-up.vault.azure.net"


class Port:
    """What ``LedgerClient`` gives, over the real commands."""
    NAMES = {"use_key_permit": "use_permit", "record_key_saved": "record_saved", "record_key_unclear": "record_unclear",
             "record_key_switched": "record_switched", "key_permit": "read_permit", "key_switch_off": "read_switch_off", "key_switch_off_begin": "begin_switch_off",
             "key_notices": "read_notices", "record_key_notice": "record_notice"}

    def __init__(self, w):
        self.w, self.lost, self.calls = w, set(), []

    def command(self, name, args=None):
        self.calls.append(name)
        if name in self.lost:
            return SimpleNamespace(kind=UNKNOWN, code=None, result=None)
        try:
            return SimpleNamespace(kind=COMMITTED, code=None, result=getattr(self.w.k, self.NAMES[name])(self.w.keys, **(args or {})))
        except LedgerRefused as exc:
            return SimpleNamespace(kind=REFUSED, code=exc.code, result=None)

    read = command


class Secrets:
    """The vault's own client, as the service uses it. Every other call is missing, so it would fail here."""

    def __init__(self):
        self.held, self.fail, self.n = {}, None, 0

    def set_secret(self, name, value, *, enabled, expires_on, content_type, tags, logging_enable):
        assert logging_enable is False and enabled is True
        if self.fail and self.fail != "after":
            raise self.fail
        self.n += 1
        version = f"{0xabc0 + self.n:032x}"
        self.held[(name, version)] = {"value": value, "enabled": True, "expires": expires_on, "tags": tags}
        if self.fail == "after":
            raise TimeoutError(value)                       # the worst case: written, no answer, and the key in the error
        return SimpleNamespace(id=f"{URL}/secrets/{name}/{version}", properties=SimpleNamespace(version=version))

    def update_secret_properties(self, name, version, *, enabled, logging_enable):
        if self.fail:
            raise self.fail
        self.held.setdefault((name, version), {})["enabled"] = enabled
        return SimpleNamespace(version=version, enabled=enabled)


@pytest.fixture
def s():
    w = World()
    port, secrets, lines = Port(w), Secrets(), []
    service = KeyService(port, KeyVault(URL, None, client=secrets), log=lambda text, flush: lines.append(text), clock=lambda: w.clock().timestamp())
    return SimpleNamespace(w=w, port=port, secrets=secrets, lines=lines, service=service)


def packet(public, permit, key=KEY):
    """As the browser does it: RSA-OAEP with SHA-256, bound to the permit."""
    return base64.b64encode(serialization.load_der_public_key(base64.b64decode(public)).encrypt(key.encode(), padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=permit.encode()))).decode()


def permit(s, purpose="billing"):
    return s.w.permit(s.w.check(purpose, FP))


def save(s, p, key=KEY):
    return s.service.save({"permit": p, "packet": packet(s.service.open({"permit": p})["key"], p, key)})


def refuses(code, fn, *args):
    with pytest.raises(Refused) as caught:
        fn(*args)
    assert caught.value.code == code and KEY not in repr(caught.value)


@pytest.mark.parametrize("purpose", PURPOSES)
def test_each_of_the_four_keys_is_saved_once_as_a_new_version(s, purpose):
    p = permit(s, purpose)
    assert save(s, p) == {"state": "saved"}
    (name, version), row = next(iter(s.secrets.held.items()))
    assert name == ENTRIES[purpose] and row["value"] == KEY and len(s.secrets.held) == 1
    slot = s.w.slot(purpose)
    assert slot["candidate"]["version"] == version and slot["active"]["version"] == V[purpose]
    assert row["expires"] == datetime.fromisoformat(slot["candidate"]["expiresAt"]) - timedelta(days=1)
    refuses("key_permit_stale", s.service.open, {"permit": p})
    assert json.loads(s.lines[0]) == {"event": "fal-key-saved", "purpose": purpose, "notice": purpose + "-000001"}
    assert s.w.k.read_notices(s.w.keys) == {"notices": []}                     # said once, and written down as said


def test_the_key_is_nowhere_but_in_the_vault(s):
    p = permit(s)
    save(s, p)
    everything = json.dumps([s.lines, [dict(r) for r in s.w.table.rows.values()], s.port.calls], default=str)
    secret = KEY.partition(":")[2]
    assert all(x not in everything for x in (KEY, secret, KEY.partition(":")[0], p))
    assert not s.service._pairs


def test_another_key_than_the_checked_one_is_never_written(s):
    refuses("key_not_the_checked_one", save, s, permit(s), "99998888-7777-6666-5555-444433332222:other-made-up")
    assert s.secrets.held == {}


@pytest.mark.parametrize("key", ["https://fal.ai/keys:x/y z", "no-colon", "a:b:c", "a:b\n", " a:b", "a:" + "b" * 150, "ä:b"])
def test_text_that_is_not_a_fal_key_is_refused_before_the_ledger_is_asked(s, key):
    p = permit(s)
    s.port.calls.clear()
    refuses("key_unreadable", save, s, p, key)
    assert "use_key_permit" not in s.port.calls and s.secrets.held == {}


def test_a_packet_for_another_permit_or_a_broken_one_is_refused_and_uses_up_the_pair(s):
    p = permit(s)
    public = s.service.open({"permit": p})["key"]
    refuses("key_unreadable", s.service.save, {"permit": p, "packet": packet(public, "0" * 64)})
    refuses("key_permit_stale", s.service.save, {"permit": p, "packet": packet(public, p)})
    public = s.service.open({"permit": p})["key"]                            # the permit itself is still good: a new pair
    refuses("key_unreadable", s.service.save, {"permit": p, "packet": "not base64 !"})
    assert s.secrets.held == {}


def test_a_pair_lives_five_minutes_and_an_invented_permit_gets_none(s):
    p = permit(s)
    public = s.service.open({"permit": p})["key"]
    s.w.clock.step(seconds=301)
    refuses("key_permit_stale", s.service.save, {"permit": p, "packet": packet(public, p)})
    refuses("key_permit_stale", s.service.open, {"permit": "0" * 64})
    for body in ({}, None, {"permit": "x"}, {"permit": p, "more": 1}, {"permit": 5}):
        refuses("invalid_request", s.service.open, body)
    assert not s.service._pairs or len(s.service._pairs) <= 1


def http(status, by_the_vault=True):
    from azure.core.exceptions import HttpResponseError
    error = HttpResponseError("text with " + KEY)
    error.status_code, error.error = status, SimpleNamespace(code="Forbidden") if by_the_vault else None
    return error


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 429])
def test_a_refusal_of_the_vault_is_final_and_changes_nothing(s, status):
    s.secrets.fail = http(status)
    refuses("vault_refused", save, s, permit(s))
    assert s.w.slot("billing")["candidate"] is None and s.secrets.held == {}


@pytest.mark.parametrize("fail", ["after", http(500), http(503), http(408), http(409), http(412), http(403, by_the_vault=False), http(429, by_the_vault=False), OSError("x")])
def test_an_unclear_write_is_reported_and_never_repeated(s, fail):
    s.secrets.fail = fail
    p = permit(s)
    assert save(s, p) == {"state": "unclear"}
    assert len(s.secrets.held) == (1 if fail == "after" else 0) and KEY not in str(s.lines)
    s.secrets.fail = None
    refuses("key_permit_stale", s.service.open, {"permit": p})
    s.w.clock.step(minutes=10)
    asked = s.w.k.read_unclear(s.w.collector)
    found = [v for (n, v), r in s.secrets.held.items() if n == asked["entry"] and r["tags"] == {"permit-mark": asked["mark"]}]
    assert s.w.k.settle_unclear(s.w.collector, mark=asked["mark"], versions=found)["state"] == ("saved" if fail == "after" else "unclear")
    assert json.loads(s.lines[0])["event"] == "fal-key-unclear"


def test_when_the_ledger_does_not_confirm_the_permit_nothing_is_written(s):
    s.port.lost = {"use_key_permit"}
    refuses("unavailable", save, s, permit(s))
    assert s.secrets.held == {}


def test_when_the_ledger_misses_the_report_the_mark_finds_the_version(s):
    s.port.lost = {"record_key_saved"}
    assert save(s, permit(s)) == {"state": "unclear"}
    s.w.clock.step(minutes=10)
    asked = s.w.k.read_unclear(s.w.collector)
    assert [r["tags"]["permit-mark"] for r in s.secrets.held.values()] == [asked["mark"]]


def test_only_the_replaced_version_is_switched_off_and_only_after_the_proof(s):
    save(s, permit(s))
    assert s.service.tidy({}) == {"off": 0}
    new = s.w.slot("billing")["candidate"]["version"]
    s.w.take_over()
    uid = s.w.use("billing", version=new, fp=FP)
    s.w.full_run(claimed=True)
    assert s.w.k.record_proof(s.w.collector, use_id=uid, worked=True) == {"state": "active"}
    s.secrets.fail = http(503)
    assert s.service.tidy({}) == {"off": 0}                                  # tried again later
    assert s.w.acct()["keyFence"] == "retire"                                # and until then nothing can be resumed
    s.port.lost = {"key_switch_off_begin"}
    s.secrets.fail = None
    assert s.service.tidy({}) == {"off": 0} and (ENTRIES["billing"], V["billing"]) not in s.secrets.held  # without the ledger's clear yes the vault is not asked
    s.port.lost = set()
    s.secrets.fail = None
    assert s.service.tidy({}) == {"off": 1} and s.service.tidy({}) == {"off": 0}
    assert s.secrets.held[(ENTRIES["billing"], V["billing"])]["enabled"] is False
    assert s.secrets.held[(ENTRIES["billing"], new)]["enabled"] is True


def test_no_other_entry_can_be_named(s):
    from fal_key_service.service import VaultRefused
    vault = s.service.vault
    for name in ("fal-render", "fal-billing-read", "fal-requests-read", "team-fal-render", "anything"):
        with pytest.raises(VaultRefused):
            vault.add_version(name, KEY, expires_on=None, mark="m")
        with pytest.raises(VaultRefused):
            vault.switch_off(name, V["billing"])
    with pytest.raises(ValueError):
        KeyVault("https://evil.example", None, client=s.secrets)
    assert s.secrets.held == {}


def test_over_http_errors_are_fixed_words(s, capfd):
    import http.client
    import threading
    known = {"Authorization": "Bearer made-up"}

    class Known:
        def check(self, path, headers):
            if headers != [known["Authorization"]]:
                raise NotACaller
            return ["tidy"]
    server = make_server(s.service, Known(), ("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, body=None, method="POST", headers=None):
        conn = http.client.HTTPConnection(*server.server_address, timeout=10)
        conn.request(method, path, body if isinstance(body, (str, bytes, type(None))) else json.dumps(body), known if headers is None else headers)
        got = conn.getresponse()
        assert got.getheader("cache-control") == "no-store" and got.getheader("server") is None
        return got.status, json.loads(got.read())
    try:
        assert call("/healthz", method="GET") == (200, {"ok": True}) and call("/x", method="GET")[0] == 404 == call("/v1/x", {})[0]
        for path in ("/v1/open", "/v1/save", "/v1/tidy"):                     # before the body is looked at
            for headers in ({}, {"Authorization": "Bearer other"}):
                assert call(path, KEY, headers=headers) == (403, {"code": "forbidden"})
        assert call("/v1/who", method="GET", headers={}) == (403, {"code": "forbidden"}) and call("/v1/who", {})[0] == 404
        p = permit(s)
        public = call("/v1/open", {"permit": p})[1]["key"]
        assert call("/v1/save", {"permit": p, "packet": packet(public, p)}) == (200, {"state": "saved"})
        assert call("/v1/save", KEY) == (400, {"code": "invalid_request"})
        assert call("/v1/save", "x" * 5000) == (413, {"code": "too_large"})
        assert call("/v1/save", [1]) == (422, {"code": "invalid_request"})
        assert call("/v1/save", b"\xff\xfe") == (400, {"code": "invalid_request"})
        assert call("/v1/open", method="PUT")[1] == {"code": "invalid_request"}
        assert call("/v1/tidy", {}) == (200, {"off": 0})
        held, real = dict(s.secrets.held), (s.service.ledger, s.service.vault)
        s.service.ledger = s.service.vault = None                            # "who" works without both, so it can change nothing
        assert call("/v1/who", method="GET") == (200, {"may": ["tidy"]}) and s.secrets.held == held
        s.service.ledger, s.service.vault = real
        s.service.ledger = None                                              # anything unforeseen, here an AttributeError
        assert call("/v1/open", {"permit": p}) == (500, {"code": "internal"})
        assert KEY not in "".join(capfd.readouterr())
    finally:
        server.shutdown()
        server.server_close()


def test_it_does_not_start_unless_it_is_switched_on():
    for env in ({}, {"FAL_KEY_SERVICE": "0"}, {"FAL_KEY_SERVICE": "true"}):
        with pytest.raises(RuntimeError, match="switched off"):
            from_env(env)
    with pytest.raises(KeyError):
        from_env({"FAL_KEY_SERVICE": "1"})


def ID(n):
    return f"00000000-0000-4000-8000-{n:012d}"


def test_only_the_named_programs_may_call_and_each_only_where_it_may():
    """The caller's own identity: signature, tenant, audience, role and the exact identity for each address."""
    import time
    from unittest.mock import MagicMock

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fal_key_callers import Callers, bearer, from_env as callers_from_env
    ours, theirs = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=ours.public_key())
    callers = Callers(tenant=ID(1), audience="api://" + ID(2), allowed={"open": [ID(3)], "save": [ID(3)], "tidy": [ID(3), ID(4)]}, jwks=jwks)

    def token(key=ours, alg="RS256", drop=(), **over):
        now = int(time.time())
        claims = {"iss": f"https://login.microsoftonline.com/{ID(1)}/v2.0", "aud": ID(2), "tid": ID(1), "oid": ID(3), "roles": ["Keys.Call"], "iat": now, "exp": now + 600, **over}
        return "Bearer " + jwt.encode({k: v for k, v in claims.items() if k not in drop}, "x" * 32 if alg == "HS256" else key, algorithm=alg, headers={"kid": "k"})
    for path in ("/v1/open", "/v1/save", "/v1/tidy"):
        callers.check(path, [token()])
    callers.check("/v1/tidy", [token(oid=ID(4))])
    assert callers.check("/v1/who", [token()]) == ["open", "save", "tidy"] and callers.check("/v1/who", [token(oid=ID(4))]) == ["tidy"]
    for other in (token(oid=ID(9)), token(roles=["Ledger.Api"])):
        with pytest.raises(NotACaller):
            callers.check("/v1/who", [other])
    bad = [[], [token(), token()], ["Basic x"], ["Bearer x"], ["Bearer " + "a" * 9000], [token(key=theirs)], [token(alg="HS256")], [token(aud=ID(9))], [token(tid=ID(9))], [token(iss="https://evil.example")],
           [token(oid=ID(9))], [token(roles=["Ledger.Api"])], [token(roles=["Keys.Call", "x"])], [token(drop=["roles"])], [token(scp="x")], [token(exp=int(time.time()) - 60)], [token(drop=["oid"])]]
    for headers in bad:
        with pytest.raises(NotACaller) as caught:
            callers.check("/v1/save", headers)
        assert str(caught.value) == "not a caller" and caught.value.__cause__ is None
    for path in ("/v1/open", "/v1/save"):                                        # the balance reader may only ask to tidy
        with pytest.raises(NotACaller):
            callers.check(path, [token(oid=ID(4))])
    good = {"FAL_KEY_SERVICE_TENANT": ID(1), "FAL_KEY_SERVICE_AUDIENCE": "api://" + ID(2), "FAL_KEY_SERVICE_CALLERS": json.dumps({x: [ID(3)] for x in ("open", "save", "tidy")})}
    for over in ({"FAL_KEY_SERVICE_TENANT": "x"}, {"FAL_KEY_SERVICE_AUDIENCE": ID(2)}, {"FAL_KEY_SERVICE_CALLERS": "{}"}, {"FAL_KEY_SERVICE_CALLERS": json.dumps({"open": [ID(3)], "save": [], "tidy": [ID(3)]})}):
        with pytest.raises(RuntimeError):
            callers_from_env({**good, **over})
    asked = []
    credential = SimpleNamespace(get_token=lambda scope: asked.append(scope) or SimpleNamespace(token="t"))
    assert bearer(good, credential) == "Bearer t" and asked == [f"api://{ID(2)}/.default"]
    with pytest.raises(RuntimeError):
        bearer({}, credential)


def test_only_the_image_makes_it_listen_to_more_than_its_own_computer(monkeypatch):
    """GitHub's security scan asked for it: the wide address is the container's choice, never the program's."""
    from inspect import signature
    from pathlib import Path

    import fal_key_service.service as service
    assert signature(make_server).parameters["address"].default == ("127.0.0.1", 8080)
    monkeypatch.setattr("ledger_identity.connect", lambda env: None)
    monkeypatch.setattr("ledger_identity.managed_identity_credential", lambda *a: None)
    monkeypatch.setattr(service, "KeyVault", lambda *a: None)
    monkeypatch.setattr(service, "make_server", lambda made, callers, address: address)
    env = {"FAL_KEY_SERVICE_TENANT": ID(1), "FAL_KEY_SERVICE_AUDIENCE": "api://" + ID(2), "FAL_KEY_SERVICE_CALLERS": json.dumps({x: [ID(3)] for x in ("open", "save", "tidy")}),
           "FAL_KEY_SERVICE": "1", "FAL_KEY_VAULT_URL": "https://synthetic.vault.azure.net", "AZURE_CLIENT_ID": "x"}
    image = (Path(service.__file__).parents[1] / "Dockerfile.keys").read_text()
    name, wide = next(line for line in image.splitlines() if line.startswith("ENV FAL_KEY_SERVICE_ADDRESS")).split()[1].split("=")
    assert from_env(env)[0] == "127.0.0.1" and from_env({**env, name: wide}) == ("0.0.0.0", 8080)
