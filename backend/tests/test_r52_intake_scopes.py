"""Release 5.2 named intake scopes: offline, no Azure service required.

While STUDIO_INTAKE_PAUSED is set, STUDIO_INTAKE_SCOPES=long-video-quotes admits
exactly the four long-video quote POST routes and nothing else. The hard stop
(STUDIO_INTAKE_PAUSED=all) ignores every scope, malformed scope settings open
nothing, and Dev quote mode keeps its own permit.
"""
import functools
import json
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
    f"/projects/{P}/long-video/quotes/{Q}/redo",               # 5.3: a new quote from a finished video
    f"/projects/{P}/long-video/images",                         # 5.4: one private reference picture
    f"/projects/{P}/long-video/quotes/{Q}/cancel",
    f"/projects/{P}/long-video/quotes/{Q}/ledger-preview",     # R184 mode: commits nothing
}
# Release 5.2.1 (ChatGPT Medium 1): the owner's cancel is the durable live
# stop and is admitted in every intake state, outside Dev quote mode.
STOP = {f"/projects/{P}/long-video/quotes/{Q}/cancel",
        f"/projects/{P}/ledger/setup/stop",                    # R184 P11: the ledger's global Stop
        f"/projects/{P}/film-services/stop"}                    # 5.4.2: voice-overs, translations, logos and looks
# R184 P11 (12-22): the owner's ledger setup steps, admitted only by the ledger-setup scope.
SETUP_SCOPE_NAME = "ledger-setup"
CHECK = "b" * 32                                              # 5.5 (R205): a check of a pasted key
VERSION_SCOPE_NAME, LOGO = "film-versions", "a" * 64         # 5.4 part 2: its own scope
IN_VERSIONS = {f"/projects/{P}/film-logos", f"/projects/{P}/film-logos/{LOGO}/treated", f"/projects/{P}/film-descriptions", f"/projects/{P}/film-scripts/parsed", f"/projects/{P}/film-scripts",
               f"/projects/{P}/film-versions/preview", f"/projects/{P}/film-versions", f"/projects/{P}/film-services/start",
               f"/projects/{P}/film-checks", f"/projects/{P}/content-overrides", f"/projects/{P}/film-viewings", f"/projects/{P}/film-viewings/{Q}/release",
               f"/projects/{P}/film-segments/{Q}/2/bin", f"/projects/{P}/film-segments/{Q}/2/back"}                   # 5.5
SETUP_STEP = "record-cutover"                                 # one of the eight fixed step names
IN_SETUP = {f"/projects/{P}/ledger/setup/{SETUP_STEP}", f"/projects/{P}/ledger/setup/{SETUP_STEP}/preview",
            *(f"/projects/{P}/fal-keys/{x}" for x in ("checks", f"checks/{CHECK}/preview", f"checks/{CHECK}/permit", "save", "discard", "discard/preview", "unclear/preview", "unclear/close", "runs/preview", "runs/close", "handover", "handover/preview", "start", "start/preview"))}       # 5.5 (R205)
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
    *{("POST", path) for path in IN_SETUP},
    *{("POST", path) for path in IN_VERSIONS},
    ("POST", f"/projects/{P}/ledger/setup/stop"),
    ("POST", f"/projects/{P}/film-services/stop"),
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
    ours = {(m, re.sub(rf"{P}|{Q}|{J}|{SETUP_STEP}|{LOGO}|{CHECK}|(?<=/)2(?=/b)", "{}", p)) for m, p in ALL_WRITES if not p.startswith("/dev/")}
    assert ours == concrete, "a write route was added or removed: update this matrix"


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_paused_with_scope_admits_only_the_scope_routes(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    assert _admitted(web[0], method, path) is (method == "POST" and (path in IN_SCOPE or path in STOP))


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_paused_without_scope_refuses_every_write(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    assert _admitted(web[0], method, path) is (method == "POST" and path in STOP)


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_hard_stop_ignores_the_scope(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    # Only the stop (owner cancel) passes the hard stop.
    assert _admitted(web[0], method, path) is (method == "POST" and path in STOP)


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
        assert _admitted(web[0], "POST", path) is (path in STOP)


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


@pytest.mark.parametrize("scopes", ["long-video-render", "long-video-render,long-video-quotes"])
def test_render_scope_never_admits_an_http_request(monkeypatch, web, scopes):
    # Release 5.2.1: the worker-only scope has no routes. Naming it on the API
    # opens nothing beyond what the quote scope (if also named) already opens.
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", scopes)
    quotes = SCOPE in scopes.split(",")
    for method, path in sorted(ALL_WRITES):
        assert _admitted(web[0], method, path) is ((quotes and path in IN_SCOPE) or path in STOP), (scopes, path)
    _flags(monkeypatch)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "long-video-render")
    for action in ("mint", "approve", "admit"):
        with pytest.raises(HTTPException):
            long_video_routes._reservation_gate(write=True, scope_action=action)
    long_video_routes._reservation_gate(write=True, scope_action="cancel")  # the stop is never scoped


def test_intake_scope_module_needs_no_web_framework():
    # The worker image has no FastAPI/Starlette; the shared module must import alone.
    import subprocess
    import sys
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    code = ("import sys; sys.path.insert(0, %r); import intake_scope; "
            "print(sorted({m.split('.')[0] for m in sys.modules} & {'fastapi', 'starlette', 'pydantic', 'azure'}))"
            % str(backend))
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "[]", (out.stdout, out.stderr)


def test_scope_helpers():
    assert set(INTAKE_SCOPE_ROUTES) == {SCOPE, "long-video-render", SETUP_SCOPE_NAME, VERSION_SCOPE_NAME}
    for path in IN_VERSIONS:
        assert intake_scope_for("POST", path) == VERSION_SCOPE_NAME and intake_scope_for("GET", path) is None
    for path in IN_SETUP:
        assert intake_scope_for("POST", path) == SETUP_SCOPE_NAME
    assert INTAKE_SCOPE_ROUTES["long-video-render"] == ()  # worker-only: no HTTP route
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
    long_video_routes._reservation_gate(write=True, scope_action="cancel")  # the stop: always
    for action in ("mint", "approve"):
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
    assert len(writes) == 13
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
    # Wiring into the containers is checked on compiled ARM below (review Low 3).


def _flags(monkeypatch):
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_QUOTES", "true")
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS", "true")


class _Permit:
    def __init__(self, ok):
        self.ok = ok

    def permits(self, *_args):
        return self.ok


@pytest.mark.parametrize("permit_ok", [True, False])
def test_route_gate_hard_stop_refuses_before_any_permit(monkeypatch, permit_ok):
    # ChatGPT review Low 2: "all" is checked before a Dev permit is considered.
    _flags(monkeypatch)
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", "true")
    with pytest.raises(HTTPException) as caught:
        long_video_routes._reservation_gate(write=True, permit=_Permit(permit_ok), action="mint",
                                            project=P, scope_action="mint")
    assert caught.value.status_code == 503


@pytest.mark.parametrize("pause", ["false", "true", None])
def test_route_gate_dev_mode_always_needs_its_permit(monkeypatch, pause):
    # ChatGPT review Low 2: with Dev quote mode requested the gate never admits
    # a write without the exact permit, even when intake is fully open.
    _flags(monkeypatch)
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    if pause is None:
        monkeypatch.delenv("STUDIO_INTAKE_PAUSED", raising=False)
    else:
        monkeypatch.setenv("STUDIO_INTAKE_PAUSED", pause)
    for permit in (None, _Permit(False)):
        with pytest.raises(HTTPException) as caught:
            long_video_routes._reservation_gate(write=True, permit=permit, action="mint",
                                                project=P, scope_action="mint")
        assert caught.value.status_code == 503
    # R2-L1: even a passing permit is trusted only with the pause exactly "true".
    if pause == "true":
        long_video_routes._reservation_gate(write=True, permit=_Permit(True), action="mint",
                                            project=P, scope_action="mint")
    else:
        with pytest.raises(HTTPException) as caught:
            long_video_routes._reservation_gate(write=True, permit=_Permit(True), action="mint",
                                                project=P, scope_action="mint")
        assert caught.value.status_code == 503
    long_video_routes._reservation_gate(write=False)


@pytest.mark.parametrize("dev,pause", [
    (None, "true"), ("false", "true"), ("", "true"), ("1", "true"), ("yes", "true"), ("TRUE", "true"),
    ("true", None), ("true", "false"), ("true", ""), ("true", "yes"), ("true", "TRUE"),
    (None, None), (None, "false"),
])
@pytest.mark.parametrize("scopes", ["", SCOPE])
def test_route_gate_refuses_a_passing_permit_outside_exact_dev_mode(monkeypatch, dev, pause, scopes):
    # ChatGPT re-review R2-L1: the gate re-checks what the middleware checked
    # before issuing a permit. A direct caller holding a passing permit is
    # refused unless the Dev flag is exactly "true" and the pause exactly "true";
    # the scope never substitutes for the permit's conditions.
    _flags(monkeypatch)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", scopes)
    for name, value in (("ENABLE_V501_DEV_QUOTE_ONLY", dev), ("STUDIO_INTAKE_PAUSED", pause)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    for action in ("mint", "approve", "cancel"):
        with pytest.raises(HTTPException) as caught:
            long_video_routes._reservation_gate(write=True, permit=_Permit(True), action=action,
                                                project=P, scope_action=action)
        assert caught.value.status_code == 503, (dev, pause, scopes, action)
    long_video_routes._reservation_gate(write=False)


def test_route_gate_admits_a_passing_permit_in_exact_dev_mode(monkeypatch):
    _flags(monkeypatch)
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", "true")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.delenv("STUDIO_INTAKE_SCOPES", raising=False)
    long_video_routes._reservation_gate(write=True, permit=_Permit(True), action="mint",
                                        project=P, scope_action="mint")
    with pytest.raises(HTTPException):
        long_video_routes._reservation_gate(write=True, permit=_Permit(False), action="mint",
                                            project=P, scope_action="mint")


@pytest.mark.parametrize("pause", ["", "TRUE", "yes", "paused", "All", "ALL"])
def test_other_pause_values_are_paused_and_admit_only_the_scope(monkeypatch, web, pause):
    # ChatGPT review L-b: only exact lower-case "all" is the hard stop. Any other
    # non-"false" value is paused: a valid scope is admitted, nothing else is.
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", pause)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SCOPE)
    for method, path in sorted(ALL_WRITES):
        assert _admitted(web[0], method, path) is (path in IN_SCOPE or path in STOP), (pause, path)
    _flags(monkeypatch)
    long_video_routes._reservation_gate(write=True, scope_action="mint")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "")
    assert all(_admitted(web[0], m, p) is (m == "POST" and p in STOP) for m, p in ALL_WRITES)


@functools.lru_cache(maxsize=None)
def _compiled(template):
    from pathlib import Path
    return _compile_source(Path(__file__).resolve().parents[2] / "infra" / template)


def _compile_source(source):
    import shutil
    import subprocess
    if not shutil.which("bicep"):
        pytest.skip("bicep CLI not on PATH")
    out = subprocess.run(["bicep", "build", str(source), "--stdout"], capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _env_values(arm, name):
    import json
    # Plain env objects ({"name": ..., "value": "[expr]"}) and env built with
    # concat (createObject('name', ..., 'value', expr)) both normalise to expr.
    text = json.dumps(arm["resources"])
    plain = [v.strip("[]") for v in re.findall(r'"name": "' + name + r'", "value": "([^"]*)"', text)]
    built = re.findall(r"createObject\('name', '" + name + r"', 'value', ((?:[a-z]+\('[A-Za-z]+'\))|'[^']*')\)", text)
    return plain + built


@pytest.mark.parametrize("template,containers", [
    ("v44-pilot-api.bicep", 1), ("v501-long-video-hosted.bicep", 2),
])
def test_compiled_templates_wire_the_hard_stop_and_scope(template, containers):
    # ChatGPT review Low 3: check the compiled ARM container settings, not the
    # Bicep source text, so a disconnected hard stop cannot pass.
    arm = _compiled(template)
    expected = "variables('intakePausedValue')"
    assert arm["variables"]["intakePausedValue"] == (
        "[if(parameters('intakeHardStop'), 'all', if(variables('effectiveIntakePaused'), 'true', 'false'))]")
    assert arm["variables"]["effectiveIntakePaused"] == (
        "[or(parameters('intakePaused'), parameters('intakeHardStop'))]")
    assert _env_values(arm, "STUDIO_INTAKE_PAUSED") == [expected] * containers
    assert _env_values(arm, "STUDIO_INTAKE_SCOPES") == ["parameters('intakeScopes')"]
    params = arm["parameters"]
    assert params["intakeHardStop"]["defaultValue"] is False
    assert params["intakePaused"]["defaultValue"] is True
    assert params["intakeScopes"]["defaultValue"] == ""
    assert params["intakeScopes"]["allowedValues"] == ["", "long-video-quotes"]


# --- ChatGPT re-review R2-L2: per-container values, not a count of matches ---
# A small evaluator for the ARM expression language as Bicep 0.48 compiles these
# templates. Each named container's whole env array is evaluated for concrete
# parameters, so a scope moved to the wrong container, or a second entry added
# through a variable or user function, changes the result and fails. Anything
# the evaluator does not understand raises instead of being skipped.
_TOKEN = re.compile(r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>-?\d+)|(?P<id>[A-Za-z_][A-Za-z0-9_]*)|(?P<p>[(),\[\].]))")


class _Opaque:
    """A deploy-time value (reference(), resourceId()) the test cannot know."""

    def __init__(self, what):
        self.what = what

    def __getitem__(self, _key):
        return self


def _tokens(text):
    pos, out = 0, []
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        m = _TOKEN.match(text, pos)
        assert m and m.end() > pos, text[pos:pos + 40]
        out.append((m.lastgroup, m.group(m.lastgroup)))
        pos = m.end()
    return out


def _parse(toks, i):
    kind, text = toks[i]
    if kind == "str":
        node, i = ("lit", text[1:-1].replace("''", "'")), i + 1
    elif kind == "num":
        node, i = ("lit", int(text)), i + 1
    else:
        assert kind == "id", toks[i:i + 3]
        name, i = text, i + 1
        if toks[i] == ("p", "."):  # namespaced user function, e.g. __bicep.roleFlags
            name, i = name + "." + toks[i + 1][1], i + 2
        assert toks[i] == ("p", "("), (name, toks[i:i + 2])
        i, args = i + 1, []
        while toks[i] != ("p", ")"):
            arg, i = _parse(toks, i)
            args.append(arg)
            if toks[i] == ("p", ","):
                i += 1
        node, i = ("call", name, args), i + 1
    while i < len(toks) and toks[i] in {("p", "["), ("p", ".")}:
        if toks[i] == ("p", "["):
            index, i = _parse(toks, i + 1)
            assert toks[i] == ("p", "]")
            node, i = ("index", node, index), i + 1
        else:
            node, i = ("index", node, ("lit", toks[i + 1][1])), i + 2
    return node, i


def _arm_string(x):
    # Azure renders string(true) as "True"; refuse rather than guess (5.2.1 review L1).
    assert not isinstance(x, bool), "string() of a boolean is not modelled"
    return x if isinstance(x, (str, _Opaque)) else json.dumps(x)


def _strict(x):
    assert isinstance(x, bool), f"boolean operator on {x!r}"
    return x


def _same(a, b):
    # ARM equals(): no True == 1, at any depth.
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


class _Arm:
    def __init__(self, arm, params, copy_index=None, context=None):
        self.arm, self.params, self.copy_index = arm, params, copy_index
        self.context = {"subscriptionId": "00000000-0000-4000-8000-00000000c0de",
                        "tenantId": "00000000-0000-4000-8000-00000000c0df", "resourceGroupName": "rg-test",
                        **(context or {})}
        self.functions = {f"{ns['namespace']}.{name}": body
                          for ns in arm.get("functions", []) for name, body in ns["members"].items()}

    def value(self, raw, scope=None):
        """Evaluate a template value: expression strings, and arrays/objects of them."""
        if isinstance(raw, str) and raw.startswith("[") and not raw.startswith("[["):
            toks = _tokens(raw[1:-1])
            node, end = _parse(toks, 0)
            assert end == len(toks), raw
            return self._eval(node, scope or {})
        if isinstance(raw, list):
            return [self.value(item, scope) for item in raw]
        if isinstance(raw, dict):
            return {key: self.value(item, scope) for key, item in raw.items()}
        return raw

    def _eval(self, node, scope):
        if node[0] == "lit":
            return node[1]
        if node[0] == "index":
            base, key = self._eval(node[1], scope), self._eval(node[2], scope)
            return base if isinstance(base, _Opaque) else base[key]
        _, name, args = node
        if name == "if":
            cond = self._eval(args[0], scope)
            assert isinstance(cond, bool), f"if() condition not understood: {cond!r}"
            return self._eval(args[1] if cond else args[2], scope)
        if name == "lambda":
            *names, body = args
            return ("lambda", [self._eval(n, scope) for n in names], body, scope)
        values = [self._eval(arg, scope) for arg in args]
        return self._call(name, values, scope)

    def _apply(self, fn, values):
        _, names, body, scope = fn
        return self._eval(body, {**scope, "__lambda": dict(zip(names, values))})

    def _call(self, name, a, scope):
        if name in self.functions:
            body = self.functions[name]
            local = {p["name"]: v for p, v in zip(body["parameters"], a)}
            return self.value(body["output"]["value"], {"__params": local})
        if name == "parameters":
            local = scope.get("__params")
            if local is not None:
                return local[a[0]]
            if a[0] in self.params:
                return self.params[a[0]]
            definition = self.arm["parameters"][a[0]]
            assert "defaultValue" in definition, f"test must supply parameter {a[0]}"
            return self.value(definition["defaultValue"])
        if name == "variables":
            return self.value(self.arm["variables"][a[0]])
        if name == "lambdaVariables":
            return scope["__lambda"][a[0]]
        if name == "copyIndex":
            assert self.copy_index is not None
            return self.copy_index + (a[0] if a else 0)
        if name in {"reference", "resourceId", "listKeys", "uniqueString", "environment"}:
            return _Opaque(name)
        if name == "concat":
            assert not any(isinstance(v, _Opaque) for v in a), "concat() of an unknown value"
            if all(isinstance(v, list) for v in a):
                return [item for v in a for item in v]
            return "".join(str(v) for v in a)
        if any(isinstance(v, _Opaque) for v in a) and name not in {"createObject", "createArray", "string"}:
            return _Opaque(name)
        fns = {
            "equals": lambda x, y: _same(x, y), "and": lambda *x: all(map(_strict, x)),
            "or": lambda *x: any(map(_strict, x)), "not": lambda x: not _strict(x), "true": lambda: True, "false": lambda: False, "null": lambda: None,
            "length": len, "empty": lambda x: len(x) == 0, "first": lambda x: x[0], "last": lambda x: x[-1],
            "split": lambda x, sep: x.split(sep), "substring": lambda x, i, n=None: x[i:] if n is None else x[i:i + n],
            "replace": lambda x, old, new: x.replace(old, new), "toLower": str.lower, "toUpper": str.upper,
            "contains": lambda x, y: y in x, "startsWith": str.startswith, "endsWith": str.endswith,
            "string": _arm_string,
            "int": int, "json": json.loads, "greater": lambda x, y: x > y, "less": lambda x, y: x < y,
            "greaterOrEquals": lambda x, y: x >= y, "lessOrEquals": lambda x, y: x <= y,
            "add": lambda x, y: x + y, "sub": lambda x, y: x - y, "mul": lambda x, y: x * y,
            "div": lambda x, y: x // y, "mod": lambda x, y: x % y, "range": lambda start, n: list(range(start, start + n)),
            "createArray": lambda *x: list(x),
            "createObject": lambda *kv: {kv[i]: kv[i + 1] for i in range(0, len(kv), 2)},
            "format": lambda f, *x: re.sub(r"\{(\d+)\}", lambda m: str(x[int(m.group(1))]), f),
            "coalesce": lambda *x: next((v for v in x if v is not None), None),
            "subscription": lambda: {"subscriptionId": self.context["subscriptionId"],
                                     "tenantId": self.context["tenantId"]},
            "tenant": lambda: {"tenantId": self.context["tenantId"]},
            "resourceGroup": lambda: {"name": self.context["resourceGroupName"], "location": "eastus",
                                      "id": "/" + self.context["resourceGroupName"]},
        }
        if name == "reduce":
            items, acc, fn = a
            for item in items:
                acc = self._apply(fn, [acc, item])
            return acc
        assert name in fns, f"unsupported ARM function in env value: {name}"
        return fns[name](*a)


def _named_containers(arm, params, context=None):
    """{container name: {var: value}} for each concrete container, jobs per role.
    The whole env array is evaluated; each intake variable must appear at most
    once, container names must be unique, and nested deployments are refused."""
    out = {}
    for resource in arm["resources"].values():
        if resource["type"] == "Microsoft.Resources/deployments":
            # Modules are not evaluated; none may create a container app or job.
            assert '"Microsoft.App/' not in json.dumps(resource), "container resource inside a module"
            continue
        if resource["type"] not in {"Microsoft.App/containerApps", "Microsoft.App/jobs"}:
            continue
        copies = [None]
        if "copy" in resource:
            copies = range(_Arm(arm, params, context=context).value(resource["copy"]["count"]))
        for index in copies:
            ev = _Arm(arm, params, index, context)
            # ChatGPT 5.2.1 Medium 2: a resource whose condition is false is not
            # deployed, so its existing settings stay as they are. Report only
            # containers this deployment would actually write.
            deployed = ev.value(resource.get("condition", True))
            assert isinstance(deployed, bool), f"condition not understood: {deployed!r}"
            if not deployed:
                continue
            for container in resource["properties"]["template"]["containers"]:
                env = ev.value(container.get("env", []))
                assert isinstance(env, list) and all(isinstance(e, dict) for e in env), container["name"]
                values = {}
                for var in ("STUDIO_INTAKE_PAUSED", "STUDIO_INTAKE_SCOPES"):
                    found = [e.get("value") for e in env if e.get("name") == var]
                    assert len(found) <= 1, (ev.value(container["name"]), var, found)
                    values[var] = found[0] if found else None
                name = ev.value(container["name"])
                assert name not in out, f"duplicate container name {name}"
                out[name] = values
    return out


# A synthetic but in-plan parameter set, so `runtime` and the branches behind it
# (operator DNS, Dev enrollment) evaluate as they would in a real deployment.
_RUN = "0123456789ab"


def _v501_params(arm, extra, context=None):
    tenant = {**_Arm(arm, {}).context, **(context or {})}["tenantId"]
    digest = "d" * 64
    params = {
        "runId": _RUN, "expectedResourceGroupId": "/rg-test", "expectedTenantId": tenant,
        "entraTenantId": tenant, "apiClientId": "00000000-0000-4000-8000-0000000000aa", "provider": "synthetic",
        "apiImage": f"acrlv{_RUN}.azurecr.io/v501/api@sha256:{digest}",
        "workerImage": f"acrlv{_RUN}.azurecr.io/v501/worker@sha256:{digest}",
        "projectId": "00000000-0000-4000-8000-0000000000a1", "ownerId": "00000000-0000-4000-8000-0000000000a2",
        "quoteId": "00000000-0000-4000-8000-0000000000a3", "quoteDigest": "e" * 64,
        "approvedCents": 1200, "notAfterUtc": "2026-12-14T12:00:00Z",
    }
    params = {k: v for k, v in params.items() if k in arm["parameters"]}  # v44 has fewer
    for key, definition in arm["parameters"].items():
        if "defaultValue" not in definition and key not in params:
            params[key] = {"string": "x", "int": 0, "bool": False}.get(definition["type"].lower(), "x")
    params.update(extra)
    unknown = set(params) - set(arm["parameters"])
    assert not unknown, f"not template parameters: {sorted(unknown)}"
    return params


_PAUSE_CASES = [(True, False, "true"), (False, False, "false"), (True, True, "all"), (False, True, "all")]


@pytest.mark.parametrize("paused,hard,expect_pause", _PAUSE_CASES)
@pytest.mark.parametrize("scopes", ["", "long-video-quotes"])
@pytest.mark.parametrize("render", [False, True])
def test_v501_each_container_gets_exactly_its_own_intake_values(paused, hard, expect_pause, scopes, render):
    arm = _compiled("v501-long-video-hosted.bicep")
    params = _v501_params(arm, {"intakePaused": paused, "intakeHardStop": hard, "intakeScopes": scopes,
                                "renderScopeEnabled": render, "deployRuntime": True})
    got = _named_containers(arm, params)
    assert set(got) == {"textvideo-api", "long-video-worker", "long-video-settlement", "long-video-assembly"}
    assert got["textvideo-api"] == {"STUDIO_INTAKE_PAUSED": expect_pause, "STUDIO_INTAKE_SCOPES": scopes}
    assert got["long-video-worker"] == {
        "STUDIO_INTAKE_PAUSED": expect_pause,
        "STUDIO_INTAKE_SCOPES": "long-video-render" if render else ""}
    for role in ("settlement", "assembly"):
        assert got[f"long-video-{role}"] == {"STUDIO_INTAKE_PAUSED": expect_pause, "STUDIO_INTAKE_SCOPES": ""}
    params_def = arm["parameters"]
    assert params_def["renderScopeEnabled"]["defaultValue"] is False
    assert params_def["intakeScopes"]["allowedValues"] == ["", "long-video-quotes"]  # API scope only


@pytest.mark.parametrize("paused,hard,expect_pause", _PAUSE_CASES)
@pytest.mark.parametrize("scopes", ["", "long-video-quotes"])
def test_v44_api_container_gets_exactly_its_intake_values(paused, hard, expect_pause, scopes):
    arm = _compiled("v44-pilot-api.bicep")
    got = _named_containers(arm, _v44_params(arm, {"intakePaused": paused, "intakeHardStop": hard,
                                                   "intakeScopes": scopes}), _V44_CONTEXT)
    assert len(got) == 1  # in plan: the app is really written
    assert list(got.values())[0] == {"STUDIO_INTAKE_PAUSED": expect_pause, "STUDIO_INTAKE_SCOPES": scopes}
    assert "renderScopeEnabled" not in arm["parameters"]  # the API stack has no worker


def test_arm_evaluator_rejects_what_it_does_not_understand():
    ev = _Arm({"parameters": {}, "variables": {}}, {})
    with pytest.raises(AssertionError):
        ev.value("[pickZones('x')]")
    with pytest.raises(AssertionError):
        ev.value("[concat(createArray(), reference('x'))]")  # cannot hide entries
    with pytest.raises(AssertionError):
        ev.value("[if(reference('x').on, 'a', 'b')]")
    assert ev.value("[if(equals('a', 'a'), 'it''s', 'no')]") == "it's"
    assert ev.value("[equals(true(), 1)]") is False
    assert ev.value("[concat(createArray(createObject('name', 'A', 'value', 'b')), createArray())]") == [
        {"name": "A", "value": "b"}]



def test_dev_quote_smoke_runs_real_permit_issuance_through_the_gate():
    # Pre-review Low (5.2.1): test 51 stubs permit issuance, so keep one CI path
    # where the real middleware issues the Dev permit and the R2-L1 gate accepts it.
    import os
    import subprocess
    import sys
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    # A minimal environment: the Dev permit refuses any credential-named
    # variable (even empty), which CI sets for every test.
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "LANG", "SYSTEMROOT", "TMPDIR"}}
    env["PYTHONPATH"] = str(repo / "backend")
    out = subprocess.run([sys.executable, str(repo / "scripts" / "v501_dev_quote_smoke.py")],
                         capture_output=True, text=True, timeout=300, env=env, cwd=repo)
    assert out.returncode == 0, out.stdout[-2000:] + out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1].startswith("PASS: 56 real API HTTP assertions"), out.stdout[-500:]


_DEV_CONTEXT = {"subscriptionId": "9cc39db6-29da-4971-9b3c-4e1a4feb83dc",
                "tenantId": "773e9051-c546-4b75-9432-90f4f8242660"}


@pytest.mark.parametrize("provider", ["synthetic", "fal"])
@pytest.mark.parametrize("armed", ["none", "worker", "settlement", "assembly"])
@pytest.mark.parametrize("drain", [False, True])
@pytest.mark.parametrize("timeline", [False, True])
@pytest.mark.parametrize("dev", [False, True])
def test_v501_intake_values_hold_on_every_branch(provider, armed, drain, timeline, dev):
    # 5.2.1 delta review M1: evaluate the Fal, drain, armed-role, timeline and Dev
    # enrollment branches too, not only the defaults.
    arm = _compiled("v501-long-video-hosted.bicep")
    in_plan_cases = []
    for paused, hard, expect_pause in _PAUSE_CASES:
        for scopes, render in (("", False), ("long-video-quotes", True)):
            extra = {"provider": provider, "armedRole": armed, "drainWorker": drain,
                     "r168JobTimelineEnabled": timeline, "deployRuntime": True, "longVideoApiEnabled": True,
                     "intakePaused": paused, "intakeHardStop": hard, "intakeScopes": scopes,
                     "renderScopeEnabled": render, "renderSecretVersion": "a" * 32,
                     "billingSecretVersion": "b" * 32, "requestsSecretVersion": "c" * 32}
            if dev:
                extra.update(devSingleApproverEnrollment=True, apiClientId="a5a09b74-aead-455f-9de7-9b844c8a8465",
                             devEnrollmentNotAfterUtc="2026-12-14T12:00:00Z", privateOperatorIngress=True,
                             privateOperatorBrowserCors=True)
            context = _DEV_CONTEXT if dev else None
            params = _v501_params(arm, extra, context)
            got = _named_containers(arm, params, context)
            case = (provider, armed, drain, timeline, dev, paused, hard, scopes, render)
            runtime = _Arm(arm, params, context=context).value("[variables('runtime')]")
            if not runtime:
                # Out of plan: nothing is written (and nothing reported).
                assert got == {}, case
                continue
            in_plan_cases.append(case)
            assert got["textvideo-api"] == {"STUDIO_INTAKE_PAUSED": expect_pause,
                                            "STUDIO_INTAKE_SCOPES": scopes}, case
            assert got["long-video-worker"] == {
                "STUDIO_INTAKE_PAUSED": expect_pause,
                "STUDIO_INTAKE_SCOPES": "long-video-render" if render else ""}, case
            for role in ("settlement", "assembly"):
                assert got[f"long-video-{role}"] == {"STUDIO_INTAKE_PAUSED": expect_pause,
                                                     "STUDIO_INTAKE_SCOPES": ""}, case
    # Every in-plan combination is checked; out-of-plan ones are only those the
    # template itself refuses (drain with an armed role; operator ingress on Fal).
    valid = (not (drain and armed != "none")) and not (dev and provider == "fal")
    assert bool(in_plan_cases) is valid, (provider, armed, drain, timeline, dev)


def test_dev_branch_is_really_evaluated():
    # Guard the guard: with the Dev context the Dev enrollment env is present.
    arm = _compiled("v501-long-video-hosted.bicep")
    extra = {
        "provider": "synthetic", "deployRuntime": True, "longVideoApiEnabled": True, "intakePaused": False,
        "devSingleApproverEnrollment": True, "apiClientId": "a5a09b74-aead-455f-9de7-9b844c8a8465",
        "devEnrollmentNotAfterUtc": "2026-12-14T12:00:00Z", "privateOperatorIngress": True,
        "privateOperatorBrowserCors": True,
    }
    ev = _Arm(arm, _v501_params(arm, extra, _DEV_CONTEXT), context=_DEV_CONTEXT)
    assert ev.value("[variables('runtime')]") is True
    assert ev.value("[variables('devEnrollmentEnabled')]") is True
    # And the in-plan Fal, drain and armed paths reach runtime as well.
    for more in ({"provider": "fal", "armedRole": "worker", "renderSecretVersion": "a" * 32},
                 {"drainWorker": True}, {"armedRole": "settlement", "provider": "fal",
                                         "billingSecretVersion": "b" * 32, "requestsSecretVersion": "c" * 32}):
        base = {"deployRuntime": True, "longVideoApiEnabled": True, **more}
        assert _Arm(arm, _v501_params(arm, base)).value("[variables('runtime')]") is True, more


@pytest.mark.parametrize("template,expected", [
    ("v44-pilot-api.bicep", ["STUDIO_INTAKE_PAUSED", "STUDIO_INTAKE_SCOPES"]),
    ("v501-long-video-hosted.bicep", ["STUDIO_INTAKE_PAUSED", "STUDIO_INTAKE_SCOPES"] * 2),
])
def test_intake_settings_appear_only_in_the_expected_container_entries(template, expected):
    # 5.2.1 delta review M1: no intake setting may hide in a variable, a user
    # function, an output or a branch the evaluator does not take.
    arm = _compiled(template)
    for section in ("variables", "functions", "outputs"):
        assert re.findall(r"STUDIO_INTAKE_[A-Z_]+", json.dumps(arm.get(section))) == [], section
    assert re.findall(r"STUDIO_INTAKE_[A-Z_]+", json.dumps(arm["resources"])) == expected


_V44_CONTEXT = {"resourceGroupName": "rg-textvideo-r4-window"}


def _v44_params(arm, extra):
    params = {"runId": "441208ae0001", "windowEndUtc": "2026-12-14T12:00:00Z", "storageAccountName": "st",
              "registryServer": "acrv437adb5497afca.azurecr.io",
              "apiImage": "acrv437adb5497afca.azurecr.io/v43/7ba0f1e07b76/api@sha256:" + "a" * 64,
              "entraTenantId": "00000000-0000-4000-8000-00000000c0df",
              "apiClientId": "00000000-0000-4000-8000-0000000000aa"}
    params.update(extra)
    assert not set(params) - set(arm["parameters"])
    return params


def _hard_stop_reaches(arm, params, context, expected):
    """Medium 2: with the hard stop requested, every expected container is
    really written by this deployment and receives "all"."""
    got = _named_containers(arm, params, context)
    return set(got) == expected and all(v["STUDIO_INTAKE_PAUSED"] == "all" for v in got.values())


_V501_ALL = {"textvideo-api", "long-video-worker", "long-video-settlement", "long-video-assembly"}


@pytest.mark.parametrize("extra", [
    {}, {"provider": "fal", "armedRole": "worker", "renderSecretVersion": "a" * 32},
    {"drainWorker": True}, {"renderScopeEnabled": True, "intakeScopes": "long-video-quotes"},
])
def test_hard_stop_is_written_to_every_container(extra):
    # ChatGPT 5.2.1 Medium 2: requesting the hard stop must update the API and
    # all three jobs; a deployment that skipped them would leave old settings.
    arm = _compiled("v501-long-video-hosted.bicep")
    params = _v501_params(arm, {"deployRuntime": True, "longVideoApiEnabled": True, "intakeHardStop": True,
                                **extra})
    assert _hard_stop_reaches(arm, params, None, _V501_ALL)
    v44 = _compiled("v44-pilot-api.bicep")
    assert _hard_stop_reaches(v44, _v44_params(v44, {"intakeHardStop": True}), _V44_CONTEXT, {"textvideo-api"})


def test_hard_stop_regression_jobs_skipped_when_stopping(tmp_path):
    # Keep ChatGPT's mutation: jobs omitted when the hard stop is requested.
    # The evaluator must see that they are not written, and the check must fail.
    import shutil
    from pathlib import Path
    infra = tmp_path / "infra"
    shutil.copytree(Path(__file__).resolve().parents[2] / "infra", infra)  # modules resolve relatively
    source = (infra / "v501-long-video-hosted.bicep").read_text()
    needle = "resource jobs 'Microsoft.App/jobs@"
    start = source.index(needle)
    cond = source.index("if (runtime)", start)
    assert cond - start < 200, "jobs resource condition moved; update this regression test"
    mutated = source[:cond] + "if (runtime && !intakeHardStop)" + source[cond + len("if (runtime)"):]
    path = infra / "v501-mutated.bicep"
    path.write_text(mutated)
    arm = _compile_source(path)
    params = _v501_params(arm, {"deployRuntime": True, "longVideoApiEnabled": True, "intakeHardStop": True})
    got = _named_containers(arm, params)
    assert set(got) == {"textvideo-api"}  # the jobs are not written
    assert not _hard_stop_reaches(arm, params, None, _V501_ALL)
    # Without the hard stop the mutated template still writes all four.
    assert set(_named_containers(arm, {**params, "intakeHardStop": False})) == _V501_ALL



@pytest.mark.parametrize("pause", [None, "", "true", "yes", "all", "false"])
@pytest.mark.parametrize("scopes", ["", SCOPE, "long-video-render", "x,x"])
def test_cancel_is_the_stop_in_every_intake_state(monkeypatch, web, pause, scopes):
    # ChatGPT 5.2.1 Medium 1: the owner's cancel fences future shot claims
    # durably; it must never be blocked by intake, not even by the hard stop.
    if pause is None:
        monkeypatch.delenv("STUDIO_INTAKE_PAUSED", raising=False)
    else:
        monkeypatch.setenv("STUDIO_INTAKE_PAUSED", pause)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", scopes)
    for path in STOP:
        assert _admitted(web[0], "POST", path) is True
    _flags(monkeypatch)
    long_video_routes._reservation_gate(write=True, scope_action="cancel")


@pytest.mark.parametrize("path", [
    f"/projects/{P}/long-video/quotes/{Q}/cancel/",
    f"/projects/{P.upper()}/long-video/quotes/{Q}/cancel",
    f"/projects/{P}/long-video/quotes/{Q}/cancelx",
    f"/projects/{P}/long-video/quotes/{Q}/approve",
    f"/projects/{P}/long-video/quotes/x/cancel",
    f"/admin/jobs/{J}/cancel",
    f"/projects/{P}/holds/{J}/cancel",
])
def test_stop_route_is_exact(monkeypatch, web, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    assert _admitted(web[0], "POST", path) is False
    assert _admitted(web[0], "PUT", f"/projects/{P}/long-video/quotes/{Q}/cancel") is False


def test_stop_route_keeps_dev_quote_mode_unchanged(monkeypatch, web):
    # Dev quote mode keeps its own permit for every write, cancel included.
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", "true")
    for path in STOP:
        assert _admitted(web[0], "POST", path) is False
    _flags(monkeypatch)
    with pytest.raises(HTTPException):
        long_video_routes._reservation_gate(write=True, scope_action="cancel")



@pytest.mark.parametrize("raw_path,path,query", [
    (f"/projects/{P}/long-video/quotes/{Q}/%63ancel".encode(), f"/projects/{P}/long-video/quotes/{Q}/cancel", b""),
    (f"//projects/{P}/long-video/quotes/{Q}/cancel".encode(), f"//projects/{P}/long-video/quotes/{Q}/cancel", b""),
    (f"/projects/{P}/long-video/quotes/{Q}/approve".encode(), f"/projects/{P}/long-video/quotes/{Q}/cancel", b""),
    (f"/projects/{P}/long-video/quotes/{Q}/cancel\n".encode(), f"/projects/{P}/long-video/quotes/{Q}/cancel\n", b""),
])
def test_stop_route_refuses_encoded_and_mismatched_paths(monkeypatch, raw_path, path, query):
    # 5.2.1 review Low: lock what the manual probe showed (raw ASGI requests).
    import asyncio
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    reached = []

    async def app(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})
    mw = JobApiAuthMiddleware(app)
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(event):
        sent.append(event)
    scope = {"type": "http", "method": "POST", "path": path, "raw_path": raw_path, "query_string": query,
             "headers": [], "scheme": "http", "server": ("t", 80), "client": ("c", 1), "root_path": "",
             "http_version": "1.1"}
    asyncio.run(mw(scope, receive, send))
    assert not reached and sent[0]["status"] == 503


def test_stop_admission_reaches_only_the_real_cancel_route(monkeypatch):
    # Against the real app's routes: under the hard stop, the admitted path
    # resolves to the long-video cancel endpoint and nothing else.
    import main
    from starlette.routing import Match
    path = f"/projects/{P}/long-video/quotes/{Q}/cancel"
    scope = {"type": "http", "method": "POST", "path": path, "root_path": ""}

    def leaves(routes, seen=None):
        seen = set() if seen is None else seen
        for route in routes:
            if id(route) in seen:
                continue
            seen.add(id(route))
            inner = getattr(route, "original_router", None)
            if inner is not None:
                yield from leaves(inner.routes, seen)
            elif hasattr(route, "endpoint"):
                yield route
    all_routes = list(leaves(main.app.router.routes))
    assert len(all_routes) > 20  # the walk really found the app
    full = [r for r in all_routes if r.matches(scope)[0] is Match.FULL]
    assert [r.endpoint for r in full] == [long_video_routes.cancel_quote]


def test_cancel_status_shapes_match_the_relay_checks():
    # The gateway and Studio accept exactly these two shapes (review Medium).
    import long_video_cancel
    from types import SimpleNamespace
    requested = long_video_cancel._status(SimpleNamespace(phase="requested", cents=None, seconds=None, bits=0))
    assert requested == {"state": "cancellation_requested", "released_cents": None, "released_seconds": None,
                         "released_shots": None, "running_attempts_stopped": False,
                         "submission_authorized": False, "automatic_retry_allowed": False}
    released = long_video_cancel._status(SimpleNamespace(phase="released", cents=300, seconds=30, bits=0b111))
    assert (released["state"], released["released_cents"], released["released_seconds"],
            released["released_shots"]) == ("cancelled", 300, 30, 3)


@pytest.mark.parametrize("method,path", sorted(ALL_WRITES))
def test_paused_with_the_setup_scope_admits_only_the_setup_routes(monkeypatch, web, method, path):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", SETUP_SCOPE_NAME)
    assert _admitted(web[0], method, path) is (method == "POST" and (path in IN_SETUP or path in STOP))
