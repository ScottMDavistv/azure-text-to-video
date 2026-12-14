"""Release 5.2 named intake scopes: offline, no Azure service required.

While STUDIO_INTAKE_PAUSED is set, STUDIO_INTAKE_SCOPES=long-video-quotes admits
exactly the four long-video quote POST routes and nothing else. The hard stop
(STUDIO_INTAKE_PAUSED=all) ignores every scope, malformed scope settings open
nothing, and Dev quote mode keeps its own permit.
"""
import re

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

import api_access
from api_access import (
    INTAKE_SCOPE_ROUTES, JobApiAuthMiddleware, intake_scope_for, intake_scope_open, intake_scopes,
)
import long_video_routes

P = "2f5544c3-0000-4000-8000-0000000000a1"  # fixed so test IDs are deterministic
Q = "6f0c1d2e-0000-4000-8000-0000000000b2"
J = "9a8b7c6d-0000-4000-8000-0000000000c3"
SCOPE = "long-video-quotes"
IN_SCOPE = {
    f"/projects/{P}/long-video/quote",
    f"/projects/{P}/long-video/quotes",
    f"/projects/{P}/long-video/quotes/{Q}/approve",
    f"/projects/{P}/long-video/quotes/{Q}/cancel",
}
# Every write route of the real app (OpenAPI at v5.1.0) plus the env-gated Dev
# enrollment writes, with concrete IDs.
ALL_WRITES = {
    ("POST", f"/admin/jobs/{J}/cancel"),
    ("POST", f"/admin/jobs/{J}/repair-synthetic-finalization"),
    ("POST", "/jobs"),
    ("POST", f"/jobs/{J}/queue"),
    ("POST", f"/jobs/{J}/retry-dispatch"),
    ("POST", f"/projects/{P}/estimates"),
    ("POST", f"/projects/{P}/holds/{J}/cancel"),
    ("POST", f"/projects/{P}/jobs"),
    ("POST", f"/projects/{P}/jobs/{J}/confirm"),
    ("PUT", f"/projects/{P}/jobs/{J}/draft"),
    ("POST", f"/projects/{P}/jobs/{J}/queue"),
    ("POST", f"/projects/{P}/one-clip-jobs"),
    ("POST", f"/projects/{P}/studio-admin/jobs/{J}/settlement"),
    ("POST", "/dev/v501/enrollment/approve"),
    ("POST", "/dev/v501/enrollment/claim"),
    *{("POST", path) for path in IN_SCOPE},
}
CLEAR = ("STUDIO_INTAKE_PAUSED", "STUDIO_INTAKE_SCOPES", "ENABLE_V501_DEV_QUOTE_ONLY",
         "ALLOW_UNAUTHENTICATED_DEV", "API_ACCESS_TOKEN")


@pytest.fixture
def web(monkeypatch):
    for name in CLEAR:
        monkeypatch.delenv(name, raising=False)
    app = FastAPI()
    calls = []

    @app.api_route("/{rest:path}", methods=["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
    def any_route(rest: str):
        calls.append(rest)
        return {"reached": rest}
    app.add_middleware(JobApiAuthMiddleware)
    return TestClient(app), calls


def _admitted(client, method, path):
    result = client.request(method, path)
    if result.status_code == 503:
        assert result.json() == {"detail": {"code": "studio_intake_paused"}}
        assert result.headers["Cache-Control"] == "no-store"
        return False
    assert result.status_code == 200, (method, path, result.status_code)
    return True


def test_route_inventory_matches_the_real_app():
    import main
    paths = main.app.openapi()["paths"]
    real = {(m.upper(), p) for p, ops in paths.items() for m in ops if m in ("post", "put", "patch", "delete")}
    concrete = {(m, re.sub(r"\{[a-z_]+\}", "{}", p)) for m, p in real}
    ours = {(m, re.sub(rf"{P}|{Q}|{J}", "{}", p)) for m, p in ALL_WRITES if not p.startswith("/dev/")}
    assert ours == concrete, "a write route was added or removed: update this matrix"


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_paused_with_scope_admits_only_the_scope_routes(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    assert _admitted(web[0], method, path) is (method == "POST" and path in IN_SCOPE)


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_paused_without_scope_refuses_every_write(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    assert _admitted(web[0], method, path) is False


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_hard_stop_ignores_the_scope(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    assert _admitted(web[0], method, path) is False


@pytest.mark.parametrize("method,path", sorted(m for m in ALL_WRITES if not m[1].startswith("/jobs")))
def test_open_intake_is_unchanged(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "false")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "")
    assert _admitted(web[0], method, path) is True


@pytest.mark.parametrize("value", [
    "long-video-quotes,", ",long-video-quotes", " long-video-quotes", "long-video-quotes ",
    "LONG-VIDEO-QUOTES", "long_video_quotes", "unknown", "long-video-quotes,unknown",
    "long-video-quotes,long-video-quotes", "long-video-quotes;", "*", "all", "true",
])
def test_malformed_scope_settings_open_nothing(monkeypatch, web, value):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", value)
    assert intake_scopes() == frozenset()
    for path in IN_SCOPE:
        assert _admitted(web[0], "POST", path) is False


@pytest.mark.parametrize("path", [
    f"/projects/{P.upper()}/long-video/quotes",
    f"/projects/{P}/long-video/quotes/",
    f"/projects/{P}/long-video/quotes/{Q}/approve/",
    f"/projects/{P}/long-video/quotes/{Q}/approve/x",
    f"/projects/{P}/long-video/quotes/{Q}",
    f"/projects/{P}/long-video/quotes/not-a-uuid/approve",
    f"/projects/{P}//long-video/quotes",
    f"//projects/{P}/long-video/quotes",
    f"/projects/{P}/long-video/quotes/{Q}/replace",
    f"/projects/{P}/long-video/export",
    f"/projects/{P}/jobs/{J}/queue",
    f"/projects/{P}/long-video/quotes%2F{Q}%2Fapprove",
])
def test_near_miss_paths_are_refused(monkeypatch, web, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    assert _admitted(web[0], "POST", path) is False


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_only_post_is_scoped(monkeypatch, web, method):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    for path in IN_SCOPE:
        assert _admitted(web[0], method, path) is False


def test_dev_quote_mode_never_uses_the_scope(monkeypatch, web):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", "true")
    for path in IN_SCOPE:
        assert _admitted(web[0], "POST", path) is False


def test_scoped_writes_still_need_the_legacy_job_token_only_where_they_did(monkeypatch, web):
    # Scope admission sits in front of, not instead of, the /jobs token check.
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    client, calls = web
    assert _admitted(client, "POST", f"/projects/{P}/long-video/quotes")
    assert calls == [f"projects/{P}/long-video/quotes"]


def test_scope_helpers():
    assert set(INTAKE_SCOPE_ROUTES) == {SCOPE}
    for path in IN_SCOPE:
        assert intake_scope_for("POST", path) == SCOPE
        assert intake_scope_for("GET", path) is None
    assert intake_scope_for("POST", None) is None
    env = {"STUDIO_INTAKE_PAUSED": "true", "STUDIO_INTAKE_SCOPES": SCOPE}
    assert intake_scope_open(SCOPE, env) is True
    assert intake_scope_open("other", env) is False
    assert intake_scope_open(SCOPE, {**env, "STUDIO_INTAKE_PAUSED": "all"}) is False
    assert intake_scope_open(SCOPE, {"STUDIO_INTAKE_PAUSED": "true"}) is False
    assert intake_scope_open(SCOPE, {"STUDIO_INTAKE_PAUSED": "false"}) is True
    assert intake_scope_open(SCOPE, {}) is False  # unset is never "open" for the scope
    assert intake_scope_open(SCOPE, {"STUDIO_INTAKE_SCOPES": SCOPE}) is False
    assert api_access.intake_paused.__module__ == "api_access"


@pytest.mark.parametrize("pause,scopes,ok", [
    (None, "", False), (None, SCOPE, False),  # unset: refused, exactly as at adee739
    ("true", SCOPE, True), ("true", "", False), ("true", "unknown", False),
    ("all", SCOPE, False), ("false", "", True), ("yes", SCOPE, True), ("yes", "", False),
])
def test_reservation_gate_follows_the_scope(monkeypatch, pause, scopes, ok):
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_QUOTES", "true")
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS", "true")
    if pause is None:
        monkeypatch.delenv("STUDIO_INTAKE_PAUSED", raising=False)
    else:
        monkeypatch.setenv("STUDIO_INTAKE_PAUSED", pause)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", scopes)
    for action in ("mint", "approve", "cancel"):
        if ok:
            long_video_routes._reservation_gate(write=True, scope_action=action)
        else:
            with pytest.raises(HTTPException) as caught:
                long_video_routes._reservation_gate(write=True, scope_action=action)
            assert caught.value.status_code == 503
    long_video_routes._reservation_gate(write=False)  # reads never depend on intake


def test_reservation_gate_still_needs_both_feature_flags(monkeypatch):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_QUOTES", "true")
    monkeypatch.delenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS", raising=False)
    with pytest.raises(HTTPException) as caught:
        long_video_routes._reservation_gate(write=True, scope_action="mint")
    assert caught.value.status_code == 404


def test_plain_path_fails_closed():
    plain = api_access._plain_path
    path = f"/projects/{P}/long-video/quotes"
    assert plain({"path": path, "raw_path": path.encode()}) == path
    assert plain({"path": path}) is None  # server gave no raw path
    assert plain({"path": path, "raw_path": path}) is None  # wrong type
    assert plain({"path": path, "raw_path": path.replace("/quotes", "/quote%73").encode()}) is None
    assert plain({"path": path, "raw_path": "/projects/é".encode()}) is None
    assert plain({"path": path, "raw_path": (path + "x").encode()}) is None


@pytest.mark.parametrize("method,path", sorted(m for m in ALL_WRITES if not m[1].startswith("/jobs")))
def test_unset_pause_middleware_is_unchanged(monkeypatch, web, method, path):
    # Unset STUDIO_INTAKE_PAUSED: the middleware admits writes exactly as at
    # adee739; scopes play no part (the route gate decides, see above).
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    assert _admitted(web[0], method, path) is True


@pytest.mark.parametrize("action", [None, "", "preview", "replace", "settle", "MINT", object()])
def test_route_gate_refuses_actions_outside_the_scope(monkeypatch, action):
    # Pre-review L2: the scope opens only its listed route-level actions.
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_QUOTES", "true")
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS", "true")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    with pytest.raises(HTTPException) as caught:
        long_video_routes._reservation_gate(write=True, scope_action=action)
    assert caught.value.status_code == 503


@pytest.mark.parametrize("dev", ["true", "1", "yes"])
def test_route_gate_ignores_the_scope_in_dev_quote_mode(monkeypatch, dev):
    # Pre-review L1: Dev quote mode never uses scopes, at either layer.
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_QUOTES", "true")
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS", "true")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", dev)
    assert intake_scope_open(SCOPE) is False
    with pytest.raises(HTTPException) as caught:
        long_video_routes._reservation_gate(write=True, scope_action="mint")
    assert caught.value.status_code == 503


def test_every_write_gate_call_names_a_scoped_action():
    import inspect
    source = inspect.getsource(long_video_routes)
    calls = re.findall(r"_reservation_gate\((write=[a-zA-Z]+)([^)]*)\)", source)
    writes = [rest for kind, rest in calls if kind != "write=False"]
    assert len(writes) == 9
    for rest in writes:
        action = re.search(r'scope_action="([a-z]+)"', rest)
        assert action and action.group(1) in api_access.INTAKE_SCOPE_ACTIONS[SCOPE], rest


@pytest.mark.parametrize("template", ["v44-pilot-api.bicep", "v501-long-video-hosted.bicep"])
def test_api_templates_carry_scope_and_hard_stop(template):
    # Pre-review L3: both API templates can set the scope and the hard stop;
    # defaults keep today's behaviour (paused, no scope, no hard stop).
    from pathlib import Path
    text = (Path(__file__).resolve().parents[2] / "infra" / template).read_text()
    assert "param intakeHardStop bool = false" in text
    assert "param intakeScopes string = ''" in text
    assert re.search(r"@allowed\(\[\s*''\s*'long-video-quotes'\s*\]\)\s*param intakeScopes", text)
    assert "{ name: 'STUDIO_INTAKE_SCOPES', value: intakeScopes }" in text
    assert "intakeHardStop ? 'all' : (effectiveIntakePaused ? 'true' : 'false')" in text
    assert "? 'true' : 'false' }" not in text.split("STUDIO_INTAKE_PAUSED", 1)[1].split("\n", 1)[0]
