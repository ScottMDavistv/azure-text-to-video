"""R184 P11 (12-22): the API's ledger setup routes and their intake scope. Offline; the ledger
client and the project-owner check are stubbed; the setup logic itself is tested in
test_r184_owner_preview.py against the real writer service."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import long_video_routes as r
from ledger_client import COMMITTED, REFUSED, Outcome
from intake_scope import intake_scope_for, intake_stop_route, SETUP_SCOPE

P = "2f5544c3-264e-42d4-8efc-89dd73a22f16"
BASE = f"/projects/{P}/ledger/setup"
CONFIRM = "c" * 64
ON = {"R184_LONG_VIDEO_MODE": "1", "R184_LEDGER_SETUP": "1", "STUDIO_INTAKE_PAUSED": "true",
      "STUDIO_INTAKE_SCOPES": "long-video-quotes,ledger-setup", "REQUIRE_JOB_API_AUTH": "true",
      "ALLOW_UNAUTHENTICATED_DEV": "false", "ENABLE_PROJECT_ROUTES": "true", "ENABLE_AUTHENTICATED_VIDEO_JOBS": "true",
      "PROJECT_OIDC_AUDIENCE": "a", "PROJECT_OIDC_ISSUER": "https://login.microsoftonline.com/t/v2.0",
      "PROJECT_OIDC_JWKS_URL": "https://login.microsoftonline.com/t/keys"}


ATTEMPT = "a1" * 16
ME = "00000000-0000-0000-0000-0000000000aa"


class FakeClient:
    def __init__(self):
        self.calls = []

    def read(self, kind, body=None):
        self.calls.append(("read", kind, body))
        if kind == "owner_preview":
            return Outcome(COMMITTED, result={"command": body["command"], "objects": ["account"], "values": {},
                                              "confirm": CONFIRM})
        if kind == "account":
            return Outcome(COMMITTED, result={"admissionStopped": True, "dispatchStopped": True, "baselineSet": False})
        return Outcome(COMMITTED, result=None)

    def command(self, name, args=None, owner_headers=None, **k):
        self.calls.append(("command", name, args, owner_headers))
        if name == "freeze_for_baseline":
            return Outcome(COMMITTED, result={"freezeId": "f" * 32})
        if name == "activation_challenge":
            return Outcome(COMMITTED, result={"challengeId": "a" * 32, "nonce": "secret", "expiresAt": "2026"})
        if name == "cancel_freeze":
            return Outcome(REFUSED, code="freeze_stale")
        return Outcome(COMMITTED, result=None)


@pytest.fixture
def api(monkeypatch):
    for k, v in ON.items():
        monkeypatch.setenv(k, v)
    import main
    fake, owners = FakeClient(), []
    monkeypatch.setattr(r, "_setup_client", lambda: fake)
    monkeypatch.setattr(r, "_setup_owner", lambda pid, auth, seen=None: (
        owners.append((pid, auth)), seen is None or seen.append(SimpleNamespace(entra_object_id=ME))))
    return TestClient(main.app), fake, owners


def post(c, path, body, **h):
    return c.post(path, json=body, headers={"Authorization": "Bearer x", **h})


def test_routes_are_off_unless_both_flags_are_on(monkeypatch, api):
    c, fake, _ = api
    for k in ("R184_LEDGER_SETUP", "R184_LONG_VIDEO_MODE"):
        monkeypatch.setenv(k, "0")
        assert c.get(BASE, headers={"Authorization": "Bearer x"}).status_code == 404
        assert post(c, BASE + "/freeze-for-baseline/preview", {"args": {}}).status_code == 404
        monkeypatch.setenv(k, "1")
    assert fake.calls == []


def test_preview_then_command_with_the_owner_token_only_on_the_command(api):
    c, fake, owners = api
    got = post(c, BASE + "/freeze-for-baseline/preview", {"args": {}})
    assert got.status_code == 200 and got.json()["confirm"] == CONFIRM
    assert fake.calls[-1] == ("read", "owner_preview", {"command": "freeze_for_baseline", "args": {}})
    got = post(c, BASE + "/freeze-for-baseline", {"args": {}, "confirm": CONFIRM, "attempt": ATTEMPT}, **{"X-Ledger-Owner-Token": "tok"})
    assert got.status_code == 200
    assert got.json() == {"state": "committed", "command": "freeze_for_baseline", "result": {"freezeId": "f" * 32}}
    _, name, args, headers = fake.calls[-1]
    assert name == "freeze_for_baseline" and args["operation_id"] == "setup:freeze_for_baseline:" + ATTEMPT
    assert headers == {"X-Ledger-Owner-Token": "tok", "X-Ledger-Confirm": CONFIRM}
    assert owners and all(o == (P, "Bearer x") for o in owners)


def test_a_deposit_preview_says_who_is_looking_and_the_command_needs_the_owner_token(api):
    """5.3.1: the look shows team money, so the writer is told who asked; the confirmation is the owner's sign-in."""
    c, fake, _ = api
    args = {"deposit_nano": 25 * 10**9}
    assert post(c, BASE + "/record-deposit/preview", {"args": args}).status_code == 200
    assert fake.calls[-1] == ("read", "owner_preview", {"command": "record_deposit", "args": args, "viewer": ME})
    body = {"args": {**args, "obs_gen": 41}, "confirm": CONFIRM, "attempt": ATTEMPT}
    calls = len(fake.calls)
    assert post(c, BASE + "/record-deposit", body).status_code == 422 and len(fake.calls) == calls
    assert post(c, BASE + "/record-deposit", body, **{"X-Ledger-Owner-Token": "tok"}).json()["state"] == "committed"
    _, name, sent, headers = fake.calls[-1]
    assert name == "record_deposit" and headers == {"X-Ledger-Owner-Token": "tok", "X-Ledger-Confirm": CONFIRM}
    assert sent == {**args, "obs_gen": 41, "operation_id": "setup:record_deposit:" + ATTEMPT}
    for bad in ({}, {"deposit_nano": "25"}, {"deposit_nano": True}, {**args, "account": "other"}):
        calls = len([x for x in fake.calls if x[0] == "command"])
        got = post(c, BASE + "/record-deposit", {"args": bad, "confirm": CONFIRM, "attempt": ATTEMPT}, **{"X-Ledger-Owner-Token": "tok"})
        assert got.status_code == 422 and len([x for x in fake.calls if x[0] == "command"]) == calls, bad


def test_a_challenge_result_never_carries_the_nonce(api):
    c, fake, _ = api
    got = post(c, BASE + "/activation-challenge", {"args": {"purpose": "activate"}, "confirm": CONFIRM, "attempt": ATTEMPT},
               **{"X-Ledger-Owner-Token": "tok"})
    assert got.json()["result"] == {"challengeId": "a" * 32, "expiresAt": "2026"}
    assert "secret" not in got.text


def test_a_writer_refusal_is_a_named_422_and_nothing_else_happens(api):
    c, fake, _ = api
    got = post(c, BASE + "/cancel-freeze", {"args": {"freeze_id": "f" * 32}, "confirm": CONFIRM, "attempt": ATTEMPT},
               **{"X-Ledger-Owner-Token": "tok"})
    assert got.status_code == 422 and got.json()["detail"]["code"] == "freeze_stale"


@pytest.mark.parametrize("path,body,headers", [
    ("/freeze-for-baseline", {"args": {}, "confirm": CONFIRM, "attempt": "a1" * 16}, {}),   # no owner token
    ("/freeze-for-baseline", {"args": {}, "confirm": CONFIRM}, {"X-Ledger-Owner-Token": "t"}),    # no attempt (P11 kit H2)
    ("/freeze-for-baseline", {"args": {}, "confirm": CONFIRM, "attempt": "XYZ"}, {"X-Ledger-Owner-Token": "t"}),
    ("/freeze-for-baseline", {"args": {}, "confirm": "short"}, {"X-Ledger-Owner-Token": "t"}),
    ("/freeze-for-baseline", {"args": {}}, {"X-Ledger-Owner-Token": "t"}),
    ("/freeze-for-baseline/preview", {"args": {}, "confirm": CONFIRM}, {}),
    ("/freeze-for-baseline/preview", {"args": {"x": 1}}, {}),
    ("/approve/preview", {"args": {}}, {}),
    ("/approve", {"args": {}, "confirm": CONFIRM}, {"X-Ledger-Owner-Token": "t"}),
])
def test_bad_requests_never_reach_the_writer(api, path, body, headers):
    c, fake, _ = api
    assert post(c, BASE + path, body, **headers).status_code in (404, 422, 503)   # 503: not a setup route at all
    assert [x for x in fake.calls if x[0] == "command" or x[1] == "owner_preview"] == []


def test_stop_and_status(api):
    c, fake, _ = api
    assert post(c, BASE + "/stop", {}).json() == {"state": "stopped"}
    st = c.get(BASE, headers={"Authorization": "Bearer x"}).json()
    assert st["account"]["admissionStopped"] is True and st["freeze"] is None and st["activation"] is None


def test_intake_admits_setup_only_with_its_scope_and_stop_always(monkeypatch, api):
    c, fake, _ = api
    assert intake_scope_for("POST", BASE + "/record-cutover") == SETUP_SCOPE
    assert intake_scope_for("POST", BASE + "/record-cutover/preview") == SETUP_SCOPE
    assert intake_scope_for("POST", BASE + "/approve") is None and intake_stop_route("POST", BASE + "/stop")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "long-video-quotes")
    got = post(c, BASE + "/freeze-for-baseline/preview", {"args": {}})
    assert got.status_code == 503 and got.json()["detail"]["code"] == "studio_intake_paused"
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "long-video-quotes,ledger-setup")
    assert post(c, BASE + "/freeze-for-baseline/preview", {"args": {}}).status_code == 503
    assert post(c, BASE + "/stop", {}).status_code == 200                       # the stop, even under "all"
    assert [x for x in fake.calls if x[1] == "owner_preview"] == []


def test_a_new_attempt_is_a_new_operation_even_with_the_same_confirmation(api):
    """ChatGPT P11 kit H2: a fresh freeze after a cancelled one has the same confirmation (same cutover and
    scope) but a new attempt ID, so it never replays the old operation's receipt."""
    c, fake, _ = api
    ops = []
    for attempt in ("a1" * 16, "b2" * 16, "b2" * 16):
        post(c, BASE + "/freeze-for-baseline", {"args": {}, "confirm": CONFIRM, "attempt": attempt},
             **{"X-Ledger-Owner-Token": "tok"})
        ops.append([x for x in fake.calls if x[0] == "command"][-1][2]["operation_id"])
    assert ops[0] != ops[1] and ops[1] == ops[2]          # a retry of the same attempt is the same operation
