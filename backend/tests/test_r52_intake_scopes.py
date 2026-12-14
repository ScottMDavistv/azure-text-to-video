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


@pytest.mark.parametrize("scopes", ["long-video-render", "long-video-render,long-video-quotes"])
def test_render_scope_never_admits_an_http_request(monkeypatch, web, scopes):
    # Release 5.2.1: the worker-only scope has no routes. Naming it on the API
    # opens nothing beyond what the quote scope (if also named) already opens.
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", scopes)
    quotes = SCOPE in scopes.split(",")
    for method, path in sorted(ALL_WRITES):
        assert _admitted(web[0], method, path) is (quotes and path in IN_SCOPE), (scopes, path)
    _flags(monkeypatch)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "long-video-render")
    for action in ("mint", "approve", "cancel", "admit"):
        with pytest.raises(HTTPException):
            long_video_routes._reservation_gate(write=True, scope_action=action)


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
    assert set(INTAKE_SCOPE_ROUTES) == {SCOPE, "long-video-render"}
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
        assert _admitted(web[0], method, path) is (path in IN_SCOPE), (pause, path)
    _flags(monkeypatch)
    long_video_routes._reservation_gate(write=True, scope_action="mint")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "")
    assert all(_admitted(web[0], m, p) is False for m, p in ALL_WRITES)


def _compiled(template):
    import json
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("bicep"):
        pytest.skip("bicep CLI not on PATH")
    source = Path(__file__).resolve().parents[2] / "infra" / template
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
# A tiny evaluator for the ARM expression subset these env values use, so each
# named container's STUDIO_INTAKE_PAUSED / STUDIO_INTAKE_SCOPES is computed for
# concrete parameters. A scope moved to the wrong container changes a value and
# fails, where a count of matching expressions would not.
_TOKEN = re.compile(r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>\d+)|(?P<id>[A-Za-z_][A-Za-z0-9_]*)|(?P<p>[(),\[\].]))")


def _tokens(text):
    pos, out = 0, []
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        assert m and m.end() > pos, text[pos:pos + 40]
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


class _Arm:
    def __init__(self, arm, params, copy_index=None):
        self.arm, self.params, self.copy_index = arm, params, copy_index

    def value(self, raw):
        if isinstance(raw, str) and raw.startswith("[") and not raw.startswith("[["):
            toks = _tokens(raw[1:-1])
            result, end = self._expr(toks, 0)
            assert end == len(toks), raw
            return result
        return raw

    def _expr(self, toks, i):
        kind, text = toks[i]
        if kind == "str":
            val, i = text[1:-1].replace("''", "'"), i + 1
        elif kind == "num":
            val, i = int(text), i + 1
        else:
            assert kind == "id" and toks[i + 1] == ("p", "("), toks[i:i + 3]
            name, i, args = text, i + 2, []
            while toks[i] != ("p", ")"):
                arg, i = self._expr(toks, i)
                args.append(arg)
                if toks[i] == ("p", ","):
                    i += 1
            i += 1
            val = self._call(name, args)
        while i < len(toks) and toks[i] in {("p", "["), ("p", ".")}:
            if toks[i] == ("p", "["):
                index, i = self._expr(toks, i + 1)
                assert toks[i] == ("p", "]")
                val, i = val[index], i + 1
            else:
                val, i = val[toks[i + 1][1]], i + 2
        return val, i

    def _call(self, name, args):
        if name == "parameters":
            (key,) = args
            if key in self.params:
                return self.params[key]
            return self.value(self.arm["parameters"][key]["defaultValue"])
        if name == "variables":
            return self.value(self.arm["variables"][args[0]])
        if name == "copyIndex":
            assert self.copy_index is not None
            return self.copy_index
        simple = {
            "if": lambda c, a, b: a if c else b, "equals": lambda a, b: a == b,
            "and": lambda *a: all(a), "or": lambda *a: any(a), "not": lambda a: not a,
            "true": lambda: True, "false": lambda: False, "length": len,
            "format": lambda f, *a: re.sub(r"\{(\d+)\}", lambda m: str(a[int(m.group(1))]), f),
        }
        assert name in simple, f"unsupported ARM function in env value: {name}"
        return simple[name](*args)


def _arg_end(text, start):
    depth, i, quoted = 0, start, False
    while i < len(text):
        ch = text[i]
        if quoted:
            if ch == "'" and text[i + 1:i + 2] == "'":
                i += 1
            elif ch == "'":
                quoted = False
        elif ch == "'":
            quoted = True
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            if depth == 0:
                return i
            depth -= 1
        elif ch == "," and depth == 0:
            return i
        i += 1
    raise AssertionError("unbalanced ARM expression")


def _container_env(container, name):
    """Every raw value expression this one container gives the named variable."""
    env = container.get("env", [])
    if isinstance(env, list):
        return [item["value"] for item in env if item.get("name") == name]
    marker = f"createObject('name', '{name}', 'value', "
    found, pos = [], env.find(marker)
    while pos != -1:
        start = pos + len(marker)
        found.append("[" + env[start:_arg_end(env, start)] + "]")
        pos = env.find(marker, start)
    return found


def _named_containers(arm, params):
    """(container name, {var: value}) for each concrete container, jobs per role."""
    out = []
    for resource in arm["resources"].values():
        if resource["type"] not in {"Microsoft.App/containerApps", "Microsoft.App/jobs"}:
            continue
        copies = [None]
        if "copy" in resource:
            copies = range(_Arm(arm, params).value(resource["copy"]["count"]))
        for index in copies:
            ev = _Arm(arm, params, index)
            for container in resource["properties"]["template"]["containers"]:
                values = {}
                for var in ("STUDIO_INTAKE_PAUSED", "STUDIO_INTAKE_SCOPES"):
                    raws = _container_env(container, var)
                    assert len(raws) <= 1, (container["name"], var, raws)
                    values[var] = ev.value(raws[0]) if raws else None
                out.append((ev.value(container["name"]), values))
    return out


_PAUSE_CASES = [(True, False, "true"), (False, False, "false"), (True, True, "all"), (False, True, "all")]


@pytest.mark.parametrize("paused,hard,expect_pause", _PAUSE_CASES)
@pytest.mark.parametrize("scopes", ["", "long-video-quotes"])
@pytest.mark.parametrize("render", [False, True])
def test_v501_each_container_gets_exactly_its_own_intake_values(paused, hard, expect_pause, scopes, render):
    arm = _compiled("v501-long-video-hosted.bicep")
    params = {"intakePaused": paused, "intakeHardStop": hard, "intakeScopes": scopes,
              "renderScopeEnabled": render}
    got = dict(_named_containers(arm, params))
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
    got = _named_containers(arm, {"intakePaused": paused, "intakeHardStop": hard, "intakeScopes": scopes})
    assert len(got) == 1
    assert got[0][1] == {"STUDIO_INTAKE_PAUSED": expect_pause, "STUDIO_INTAKE_SCOPES": scopes}
    assert "renderScopeEnabled" not in arm["parameters"]  # the API stack has no worker


def test_arm_evaluator_rejects_what_it_does_not_understand():
    with pytest.raises(AssertionError):
        _Arm({"parameters": {}, "variables": {}}, {}).value("[toUpper('x')]")
    assert _Arm({"parameters": {}, "variables": {}}, {}).value("[if(equals('a', 'a'), 'it''s', 'no')]") == "it's"

