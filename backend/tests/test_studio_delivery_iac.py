"""R4 A25: Studio delivery templates (offline, real Bicep CLI)."""
import json
import pathlib
import shutil
import subprocess

import pytest

INFRA = pathlib.Path(__file__).resolve().parents[2] / "infra"
pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="bicep CLI unavailable")


def build(name):
    return json.loads(subprocess.run(["bicep", "build", str(INFRA / name), "--stdout"], check=True,
                                     capture_output=True, text=True, timeout=120).stdout)


def test_synthetic_worker_has_no_provider_key_and_no_paid_switch():
    text = json.dumps(build("synthetic-worker-job.bicep"))
    for forbidden in ("FAL_KEY", "fal-api-key", "keyVaultUrl", "ENABLE_PAID", "ENABLE_FAL_ONE_CLIP",
                      "ENABLE_LIVE_VIDEO_RENDERING", "ACKNOWLEDGE_PROVIDER_BILLING_RISK"):
        assert forbidden not in text
    source = (INFRA / "synthetic-worker-job.bicep").read_text()
    assert "'synthetic_worker_cli.py'\n            '--once'" in source
    assert "triggerType: 'Manual'" in source and "Schedule" not in source.replace("schedule", "")
    assert "replicaRetryLimit: 0" in source and "{ name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }" in source
    assert "syntheticQueueName != 'textvideo-jobs'" in source


def test_api_journey_is_off_by_default_and_never_paid():
    source = (INFRA / "backend-app.bicep").read_text()
    assert "param enableStudioJourney string = 'false'" in source
    assert "@allowed(['http://localhost:5173'])" in source
    text = json.dumps(build("backend-app.bicep"))
    assert "ENABLE_PAID" not in text and "FAL_KEY" not in text
    assert "allowCredentials" in text and "corsPolicy" in text


def test_api_image_must_be_digest_pinned_and_journey_excludes_paid_intake():
    source = (INFRA / "backend-app.bicep").read_text()
    assert "param backendImage string\n" in source  # no tag default
    assert "resource backendApp 'Microsoft.App/containerApps@2024-03-01' = if (deployApi)" in source
    assert "var deployApi = apiImageIsPinned && !journeyConflict" in source
    assert "enableOneClipIntake == 'true' || legacyJobsAuth" in source


def test_window_scope_names_agree_across_templates():
    # A18 round 3 (A25 §5): the API, the worker and the roles template all derive the
    # window's container, table and queue from the one run ID, the same way.
    for name in ("backend-app.bicep", "synthetic-worker-job.bicep", "roles-private.bicep"):
        if not (INFRA / name).exists():  # roles-private.bicep arrives with A18 on the combined branch
            continue
        text = (INFRA / name).read_text()
        for pattern in ("'r4w-${", "'R4w${"):
            assert pattern in text, (name, pattern)
    api = (INFRA / "backend-app.bicep").read_text()
    assert "param syntheticQueueName string = 'textvideo-synthetic'" in api  # legacy profile only


# --- ChatGPT verdict A25-M4/M5: evaluated combinations ------------------------
# `bicep snapshot` evaluates each template OFFLINE with concrete parameters and
# returns the resources ARM would deploy, with every expression resolved. No
# Azure call; a dummy subscription is used.

import tempfile

PINNED_API = "acrtextvideo1794671698.azurecr.io/textvideo-api@sha256:" + "a" * 64
PINNED_WORKER = "acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:" + "b" * 64
WINDOW_END = "2026-12-03T23:00:00Z"
RUN = "0123456789ab"
PRIVATE = {"containerAppsEnvironmentName": "cae-textvideo-priv", "backendAppName": "ca-textvideo-api-priv",
           "windowEndUtc": WINDOW_END, "a18RunId": RUN, "backendIdentityName": "id-textvideo-api-win"}
WINDOW_SCOPES = {"account": "sttextvideo1794671698", "table": f"R4w{RUN}", "videoContainer": f"r4w-{RUN}",
                 "syntheticQueue": f"r4w-{RUN}"}
OWNER_IP = "203.0.113.7"


def snapshot(template, **params):
    """Return (resources, outputs) or raise CalledProcessError if parameters are refused."""
    if template == "synthetic-worker-job.bicep":
        params.setdefault("windowEndUtc", WINDOW_END)
        params.setdefault("a18RunId", RUN)
    with tempfile.TemporaryDirectory() as directory:
        work = pathlib.Path(directory)
        shutil.copy(INFRA / template, work / template)
        lines = [f"using '{template}'"] + [f"param {k} = {json.dumps(v)}".replace('"', "'")
                                           for k, v in params.items()]
        (work / "case.bicepparam").write_text("\n".join(lines) + "\n")
        subprocess.run(["bicep", "snapshot", str(work / "case.bicepparam"), "--mode", "overwrite",
                        "--subscription-id", "00000000-0000-0000-0000-000000000000",
                        "--resource-group", "rg-textvideo-dev", "--location", "eastus"],
                       check=True, capture_output=True, text=True, timeout=120)
        data = json.loads((work / "case.snapshot.json").read_text())
    return data["predictedResources"], data.get("outputs", {})


def evaluate_condition(expression, params, variables=None):
    """Strictly evaluate the residual boolean ARM expression `bicep snapshot`
    leaves when a @secure parameter is involved. Only and/or/not/true/false/
    empty/equals/parameters and string literals are allowed; anything else
    fails the test rather than being guessed."""
    import re
    assert expression.startswith("[") and expression.endswith("]")
    tokens = re.findall(r"'(?:[^']|'')*'|[A-Za-z]+|\d+|[(),]", expression[1:-1])
    position = 0

    def take():
        nonlocal position
        position += 1
        return tokens[position - 1]

    def value():
        token = take()
        if token.startswith("'"):
            return token[1:-1].replace("''", "'")
        if token.isdigit():
            return int(token)
        assert tokens[position] == "(", token
        take()
        args = []
        while tokens[position] != ")":
            args.append(value())
            if tokens[position] == ",":
                take()
        take()
        functions = {
            "and": lambda *a: all(a), "or": lambda *a: any(a), "not": lambda a: not a,
            "true": lambda: True, "false": lambda: False, "empty": lambda a: len(a) == 0,
            "equals": lambda a, b: a == b, "length": lambda a: len(a), "parameters": lambda name: params.get(name, ""),
            "variables": lambda name: (variables or {})[name],
        }
        assert token in functions, "unsupported ARM function in condition: " + token
        return functions[token](*args)

    result = value()
    assert position == len(tokens) and isinstance(result, bool)
    return result


def api_app(**params):
    resources, outputs = snapshot("backend-app.bicep", **params)
    apps = [r for r in resources if r["type"] == "Microsoft.App/containerApps"]
    assert len(apps) <= 1
    if apps and isinstance(apps[0].get("condition"), str):
        # A @secure parameter leaves a residual expression that can name template variables. Their
        # values come from evaluating the same parameters without the secure one (the template
        # exposes them as outputs), so the test never re-implements template logic.
        plain = {k: v for k, v in params.items() if k != "jobsApiTokenSecretUri"}
        _, plain_outputs = snapshot("backend-app.bicep", **plain)
        variables = {name: output(plain_outputs, name) for name in ("windowProfile", "profileValid")}
        if not evaluate_condition(apps[0]["condition"], params, variables):
            return None, outputs
    return (apps[0] if apps else None), outputs


def env_of(app):
    return {e["name"]: e.get("value", "<secretRef>") for e in app["properties"]["template"]["containers"][0]["env"]}


def output(outputs, name):
    value = outputs[name]
    return value["value"] if isinstance(value, dict) and "value" in value else value


def test_evaluated_studio_journey_on_private_environment():
    app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                           enableStudioJourney="true", ownerIngressIp=OWNER_IP, **PRIVATE)
    assert app["name"] == "ca-textvideo-api-priv"
    assert app["properties"]["environmentId"].endswith("/managedEnvironments/cae-textvideo-priv")
    assert app["properties"]["template"]["containers"][0]["image"] == PINNED_API
    ingress = app["properties"]["configuration"]["ingress"]
    assert ingress["external"] is True and ingress["allowInsecure"] is False
    assert [r["ipAddressRange"] for r in ingress["ipSecurityRestrictions"]] == [OWNER_IP + "/32"]
    assert ingress["corsPolicy"]["allowedOrigins"] == ["http://localhost:5173"]
    assert ingress["corsPolicy"]["allowCredentials"] is False
    env = env_of(app)
    assert env["AZURE_SYNTHETIC_JOBS_QUEUE"] == f"r4w-{RUN}"
    assert env["ENABLE_SYNTHETIC_VIDEO_DISPATCH"] == "true" and env["ENABLE_VIDEO_DOWNLOADS"] == "true"
    assert env["ENABLE_ONE_CLIP_INTAKE"] == "false" and env["ONE_CLIP_INTAKE_OWNER_ID"] == ""
    assert "API_ACCESS_TOKEN" not in env and not app["properties"]["configuration"]["secrets"]
    assert not any(k.startswith(("ENABLE_PAID", "FAL", "ENABLE_LIVE", "ENABLE_FAL")) for k in env)
    assert app["properties"]["template"]["scale"]["maxReplicas"] == 1
    assert output(outputs, "studioReachable") is True
    assert output(outputs, "syntheticQueueName") == f"r4w-{RUN}"


def test_evaluated_journey_off_is_internal_without_cors_or_synthetic_dispatch():
    app, outputs = api_app(backendImage=PINNED_API)
    ingress = app["properties"]["configuration"]["ingress"]
    assert ingress["external"] is False and ingress["ipSecurityRestrictions"] == []
    assert ingress.get("corsPolicy") is None
    env = env_of(app)
    assert "AZURE_SYNTHETIC_JOBS_QUEUE" not in env and "ENABLE_SYNTHETIC_VIDEO_DISPATCH" not in env
    assert env["ENABLE_PROJECT_ROUTES"] == "false"
    assert output(outputs, "studioReachable") is False and output(outputs, "syntheticQueueName") == ""


@pytest.mark.parametrize("params", [
    {"enableOneClipIntake": "true", "oneClipIntakeOwnerId": "c7e6a845-cb0c-468c-9a18-1e9df0b20545", **PRIVATE},
    {"jobsApiTokenSecretUri": "https://kv-textvideo-1794671698.vault.azure.net/secrets/jobs-token", **PRIVATE},
    {"containerAppsEnvironmentName": "cae-textvideo-dev", "backendAppName": "ca-textvideo-api-priv"},
    {"containerAppsEnvironmentName": "cae-textvideo-priv", "backendAppName": "ca-textvideo-api-dev"},
    {"containerAppsEnvironmentName": "cae-textvideo-priv", "backendAppName": "ca-textvideo-api-other"},
    {**PRIVATE, "a18RunId": ""},
    {**PRIVATE, "backendIdentityName": "id-textvideo-api-dev"},
], ids=["paid-intake", "legacy-token", "old-environment", "same-name-as-rollback-target", "unexpected-name",
        "journey-without-window-run", "window-with-old-identity"])
def test_evaluated_journey_conflicts_deploy_nothing(params):
    app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                           enableStudioJourney="true", ownerIngressIp=OWNER_IP, **params)
    assert app is None
    # Re-review R4-11: nothing deployed is never reported as reachable, even
    # though these inputs make the journey and the owner ingress valid.
    reachable = output(outputs, "studioReachable")
    if isinstance(reachable, str):
        plain = {k: v for k, v in params.items() if k != "jobsApiTokenSecretUri"}
        _, plain_outputs = snapshot("backend-app.bicep", backendImage=PINNED_API, enableProjectRoutes="true",
                                    enableStudioJourney="true", ownerIngressIp=OWNER_IP, **plain)
        reachable = evaluate_condition(reachable, {**params, "ownerIngressIp": OWNER_IP},
                                       {"journeyOn": True, "externalIngress": True,
                                        **{n: output(plain_outputs, n) for n in ("windowProfile", "profileValid")}})
    assert reachable is False
    backend_id = output(outputs, "backendAppId")
    # A residual expression (secure parameter) still names the not-deployed reason.
    assert backend_id.startswith("NOT_DEPLOYED") or "NOT_DEPLOYED_JOURNEY_CONFLICT" in backend_id


@pytest.mark.parametrize("image", [
    "acrtextvideo1794671698.azurecr.io/textvideo-api:latest",
    "acrtextvideo1794671698.azurecr.io/textvideo-api@sha256:" + "A" * 64,
    "evil.azurecr.io/textvideo-api@sha256:" + "a" * 64,
    "acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:" + "a" * 64,
])
def test_evaluated_unpinned_or_foreign_api_image_deploys_nothing(image):
    app, outputs = api_app(backendImage=image, enableProjectRoutes="true",
                           enableStudioJourney="true", ownerIngressIp=OWNER_IP, **PRIVATE)
    assert app is None and output(outputs, "backendAppId") == "NOT_DEPLOYED_IMAGE_NOT_DIGEST_PINNED"
    assert output(outputs, "studioReachable") is False   # re-review R4-11


@pytest.mark.parametrize("ip", ["", "010.0.0.1", "203.0.113.7/24", "2001:db8::1"])
def test_evaluated_journey_without_a_canonical_owner_ip_is_unreachable(ip):
    try:
        app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                               enableStudioJourney="true", ownerIngressIp=ip, **PRIVATE)
    except subprocess.CalledProcessError:
        return  # parseCidr refused the malformed value: nothing deploys
    # A18 round 3 (D11, H4): the window app is the owner-only external app or nothing at all.
    assert app is None and output(outputs, "studioReachable") is False


def test_evaluated_queue_name_cannot_drift():
    with pytest.raises(subprocess.CalledProcessError):
        api_app(backendImage=PINNED_API, syntheticQueueName="textvideo-jobs")
    with pytest.raises(subprocess.CalledProcessError):  # the worker has no queue parameter at all
        snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER, syntheticQueueName="other")


def test_evaluated_worker_is_manual_bounded_and_bound_to_the_same_queue():
    resources, outputs = snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER)
    [job] = [r for r in resources if r["type"] == "Microsoft.App/jobs"]
    config = job["properties"]["configuration"]
    assert job["name"] == "caj-textvideo-synthetic-priv"
    assert job["properties"]["environmentId"].endswith("/managedEnvironments/cae-textvideo-priv")
    assert config["triggerType"] == "Manual" and "scheduleTriggerConfig" not in config
    assert config["manualTriggerConfig"] == {"parallelism": 1, "replicaCompletionCount": 1}
    assert config["replicaRetryLimit"] == 0 and config["replicaTimeout"] == 1200
    assert config["secrets"] == []
    env = env_of(job)
    assert env["AZURE_SYNTHETIC_JOBS_QUEUE"] == f"r4w-{RUN}"
    assert env["VIDEO_RENDER_PROVIDER"] == "disabled" and env["VIDEO_PROVIDER"] == "disabled"
    assert not any(k.startswith(("ENABLE_PAID", "FAL", "ENABLE_LIVE", "ENABLE_FAL")) for k in env)
    api, api_outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                               enableStudioJourney="true", ownerIngressIp=OWNER_IP, **PRIVATE)
    assert env_of(api)["AZURE_SYNTHETIC_JOBS_QUEUE"] == env["AZURE_SYNTHETIC_JOBS_QUEUE"]
    assert output(outputs, "syntheticQueueName") == output(api_outputs, "syntheticQueueName")
    assert output(outputs, "triggerType") == "Manual"


@pytest.mark.parametrize("image", ["acrtextvideo1794671698.azurecr.io/textvideo-worker:latest",
                                   "acrtextvideo1794671698.azurecr.io/textvideo-api@sha256:" + "b" * 64])
def test_evaluated_unpinned_worker_deploys_nothing(image):
    resources, outputs = snapshot("synthetic-worker-job.bicep", workerImage=image)
    assert not [r for r in resources if r["type"] == "Microsoft.App/jobs"]


def test_worker_cannot_target_the_old_environment():
    with pytest.raises(subprocess.CalledProcessError):
        snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER, environmentName="cae-textvideo-dev")


def test_condition_evaluator_is_strict():
    expr = "[and(true(), not(or(false(), not(empty(parameters('x'))))))]"
    assert evaluate_condition(expr, {"x": ""}) is True
    assert evaluate_condition(expr, {"x": "set"}) is False
    with pytest.raises(KeyError):          # an unknown variable is never guessed
        evaluate_condition("[variables('y')]", {})
    with pytest.raises(AssertionError):    # an unsupported function is refused
        evaluate_condition("[reference('x')]", {})



# --- ChatGPT re-review R4-10: one storage target across API, worker and roles ---

def test_evaluated_api_and_worker_bind_the_same_storage_target():
    _, api_outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                             enableStudioJourney="true", ownerIngressIp=OWNER_IP, **PRIVATE)
    _, worker_outputs = snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER)
    assert output(api_outputs, "storageTarget") == WINDOW_SCOPES
    assert output(worker_outputs, "storageTarget") == WINDOW_SCOPES


@pytest.mark.parametrize("override", [
    {"storageAccountName": "stother"}, {"jobsTableName": "OtherJobs"},
    {"videoContainerName": "oneclip-pilot"}, {"identityName": "id-other"},
])
def test_evaluated_worker_refuses_any_other_storage_target_or_identity(override):
    with pytest.raises(subprocess.CalledProcessError):
        snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER, **override)


def test_evaluated_api_refuses_another_identity():
    with pytest.raises(subprocess.CalledProcessError):
        api_app(backendImage=PINNED_API, backendIdentityName="id-other")


def test_api_storage_env_matches_the_bound_target():
    app, _ = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                     enableStudioJourney="true", ownerIngressIp=OWNER_IP, **PRIVATE)
    env = env_of(app)
    assert (env["AZURE_STORAGE_ACCOUNT"], env["AZURE_JOBS_TABLE"], env["AZURE_BLOB_CONTAINER"]) == (
        "sttextvideo1794671698", f"R4w{RUN}", f"r4w-{RUN}")



# --- pre-review M-3: window apps are tagged and report what they created -------

def test_evaluated_window_apps_carry_ownership_tags_and_created_ids():
    app, api_outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                               enableStudioJourney="true", ownerIngressIp=OWNER_IP, **PRIVATE)
    assert app["tags"] == {"release": "r4-a18", "windowEndUtc": WINDOW_END, "a18Run": RUN}
    created = output(api_outputs, "createdResourceIds")
    assert len(created) == 1 and "ca-textvideo-api-priv" in json.dumps(created)
    assert output(api_outputs, "windowEndUtc") == WINDOW_END
    resources, worker_outputs = snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER)
    [job] = [r for r in resources if r["type"] == "Microsoft.App/jobs"]
    assert job["tags"] == {"release": "r4-a18", "windowEndUtc": WINDOW_END, "a18Run": RUN}
    assert "caj-textvideo-synthetic-priv" in json.dumps(output(worker_outputs, "createdResourceIds"))


def test_evaluated_journey_without_a_window_end_deploys_nothing():
    params = {**PRIVATE}
    params.pop("windowEndUtc")
    app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true",
                           enableStudioJourney="true", ownerIngressIp=OWNER_IP, **params)
    assert app is None and output(outputs, "createdResourceIds") == []


def test_worker_requires_a_window_end():
    with pytest.raises(subprocess.CalledProcessError):
        snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER, windowEndUtc="")


# --- A18 round 3 (A25 §5, ChatGPT H4): the window profile --------------------------

@pytest.mark.parametrize("run", ["0123456789AB", "0123456789", "0123456789xz"])
def test_evaluated_window_profile_with_a_bad_run_id_deploys_nothing(run):
    try:
        app, _ = api_app(backendImage=PINNED_API, enableProjectRoutes="true", enableStudioJourney="true",
                         ownerIngressIp=OWNER_IP, **{**PRIVATE, "a18RunId": run})
    except subprocess.CalledProcessError:
        return
    assert app is None
    resources, _ = snapshot("synthetic-worker-job.bicep", workerImage=PINNED_WORKER, a18RunId=run) \
        if len(run) == 12 else ([], {})
    assert not [r for r in resources if r["type"] == "Microsoft.App/jobs"]


def test_evaluated_window_profile_requires_owner_ingress():  # D11: never internal-only or open
    app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true", enableStudioJourney="true",
                           **PRIVATE)
    assert app is None and output(outputs, "studioReachable") is False


@pytest.mark.parametrize("override", [{"entraTenantId": "00000000-0000-0000-0000-000000000001"},
                                      {"apiClientId": "00000000-0000-0000-0000-000000000002"},
                                      {"windowEndUtc": "2026-12-03 23:00:00Z"}, {"windowEndUtc": "2026-12-03T23:00:00+"},
                                      {"windowEndUtc": "2026-1x-03T23:00:00Z"}, {"windowEndUtc": "20261203T230000Z...."}])
def test_r3_07_window_profile_pins_entra_and_the_end_time_shape(override):
    """R3-07: a window API that trusts another tenant or client, or carries a malformed end time, deploys nothing."""
    app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true", enableStudioJourney="true",
                           ownerIngressIp=OWNER_IP, **{**PRIVATE, **override})
    assert app is None and output(outputs, "profileValid") is False


def test_r3_07_pinned_window_profile_still_deploys():
    app, outputs = api_app(backendImage=PINNED_API, enableProjectRoutes="true", enableStudioJourney="true",
                           ownerIngressIp=OWNER_IP, **PRIVATE)
    assert app is not None and output(outputs, "profileValid") is True


def test_evaluated_legacy_profile_refuses_the_window_identity():
    app, _ = api_app(backendImage=PINNED_API, backendIdentityName="id-textvideo-api-win")
    assert app is None


def test_evaluated_window_app_runtime_identity_registry_and_secrets():  # H4
    app, _ = api_app(backendImage=PINNED_API, enableProjectRoutes="true", enableStudioJourney="true",
                     ownerIngressIp=OWNER_IP, **PRIVATE)
    assert app["identity"]["type"] == "UserAssigned"
    [ident] = list(app["identity"]["userAssignedIdentities"])
    assert "id-textvideo-api-win" in ident
    config = app["properties"]["configuration"]
    assert config["secrets"] == [] and config["activeRevisionsMode"] == "Single"
    assert [r["server"] for r in config["registries"]] == ["acrtextvideo1794671698.azurecr.io"]
    assert "id-textvideo-api-win" in config["registries"][0]["identity"]
    env = env_of(app)
    assert env["REQUIRE_JOB_API_AUTH"] == "true" and env["ALLOW_UNAUTHENTICATED_DEV"] == "false"
    assert env["ENABLE_PROJECT_ROUTES"] == "true" and "<secretRef>" not in env.values()
    assert "AZURE_CLIENT_ID" in env
    assert "AZURE_JOBS_QUEUE" not in env  # L-17: the window never names the shared jobs queue


def test_l17_legacy_profile_keeps_the_shared_jobs_queue():
    app, _ = api_app(backendImage=PINNED_API)
    assert app is not None and env_of(app)["AZURE_JOBS_QUEUE"] == "textvideo-jobs"
