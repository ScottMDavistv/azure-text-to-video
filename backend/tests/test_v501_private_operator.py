"""Independent Dev operator receipts: dummy signed identities and local storage only."""
from datetime import datetime, timezone
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID
import json
import socket

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest
from requests.structures import CaseInsensitiveDict

from hosted_lv_fakes import MemTable
import long_video_client as client
import long_video_dev_identity as identity
import long_video_stack_setup as setup
import project_oidc


def uid(i):
    return str(UUID(int=i))


RUN, TENANT, AUDIENCE, SUBSCRIPTION = "0123456789ab", uid(101), uid(102), uid(103)
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
API = f"https://ca-lv-api-{RUN}.fixture.eastus.azurecontainerapps.io"
PROJECT, QUOTE = uid(104), uid(105)
RG = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-only-dev"
ACCOUNT, TABLE = f"stlv{RUN}", f"LvJobsS{RUN}"


def env(**more):
    return {"LV_OPERATOR_DEV_ONLY": "true", "LV_RUN_ID": RUN, "LV_API_BASE": API,
            "LV_APPROVED_API_BASE": API, "V50_LONG_VIDEO_PROJECT_ID": PROJECT,
            "LV_OWNER_SUBJECT_DIGEST": "a" * 64, "LV_NONOWNER_SUBJECT_DIGEST": "b" * 64, **more}


def token(_env, role):
    return "fixture-bearer-" + role


def never(*_args, **_kwargs):
    pytest.fail("unexpected connection or credential request")


@pytest.fixture(autouse=True)
def network_fenced(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", never)
    monkeypatch.setattr(socket, "getaddrinfo", never)


class Response:
    def __init__(self, status, headers, body):
        self.status_code = status
        self.headers = CaseInsensitiveDict(headers)
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    @property
    def content(self):
        pytest.fail("client must not buffer the full response")

    def iter_content(self, *, chunk_size):
        assert chunk_size <= 64 * 1024
        yield from self.body


def json_response(status, body):
    return Response(status, {"content-type": "application/json"}, (json.dumps(body).encode(),))


def api_responses(fn):
    return SimpleNamespace(request=fn)


def test_preflight_real_app_without_auth(monkeypatch):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    from fastapi.testclient import TestClient
    from main import app

    http = TestClient(app)
    calls = []

    def request(method, url, headers, json=None, **opts):
        assert url.startswith(API) and "Authorization" not in headers
        assert opts["stream"] is True and opts["allow_redirects"] is False
        calls.append((method, url[len(API):]))
        with http.stream(method, url[len(API):], headers=headers, json=json) as r:
            return Response(r.status_code, r.headers, tuple(r.iter_bytes(chunk_size=65536)))

    got = client.call("preflight", env=env(), session=api_responses(request), token_source=never)
    assert got == {"action": "preflight", "state": "closed_intake_verified", "status": 503}
    assert len(calls) == 3


def test_private_probe_does_not_treat_platform_404_as_success():
    result = client.call("preflight", env=env(), session=api_responses(lambda *a, **k: json_response(404, {})),
                         token_source=never)
    assert result["reason"] == "private_health_unverified"


@pytest.mark.parametrize("change", [
    {"LV_OWNER_TOKEN": "old-token"}, {"LV_ADMIN_TOKEN": "old-token"},
    {"AZURE_ACCESS_TOKEN": "old-token"},
    {"CONTAINER_APP_JOB_NAME": "unexpected-job"},
    {"LV_APPROVED_API_BASE": API + ".wrong.example"},
    {"LV_RUN_ID": "abcdef012345"},
])
def test_bad_client_config_refuses_before_credential_or_network(change):
    got = client.call("preview", env=env(**change), session=api_responses(never), token_source=never)
    assert got["state"] == "held"
    assert "old-token" not in json.dumps(got)


@pytest.mark.parametrize(("action", "want_status", "auth"), [
    ("deny-signed-out", 401, None), ("deny-wrong-owner", 403, "Bearer fixture-bearer-nonowner")])
def test_export_denials_prove_json_not_media(action, want_status, auth):
    def request(_method, _url, headers, **_):
        assert headers.get("Authorization") == auth
        return json_response(want_status, {"detail": {"code": "refused"}})
    r = client.call(action, quote=QUOTE, env=env(), session=api_responses(request), token_source=token if auth else never)
    assert r == {"action": action, "status": want_status, "media_bytes": 0}


def test_network_guard_blocks_public_destination_before_identity(monkeypatch):
    def public(*_, **_k):
        return [(socket.AF_INET, None, None, None, ("198.51.100.1", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", public)
    assert client.call("preview", env=env(), token_source=never)["reason"] == "private_destination_unverified"


@pytest.mark.parametrize("fault", ["none", "checksum", "truncated", "suffix", "etag", "range416"])
def test_streamed_checksum_and_all_ranges(fault):
    size = 101 * 1024 * 1024 + 49
    chunk = b"q" * 65536
    count, extra = divmod(size, len(chunk))
    expected = sha256()
    for _ in range(count):
        expected.update(chunk)
    expected.update(chunk[:extra])
    seen = []

    def request(method, url, headers, **opts):
        assert method == "GET" and url.endswith(f"/{QUOTE}/export") and opts["stream"] is True
        assert headers["Authorization"] == "Bearer fixture-bearer-owner"
        seen.append(headers.get("Range"))
        head = {"content-type": "video/mp4", "cache-control": "private, no-store",
                "accept-ranges": "bytes", "etag": '"fixture-etag"'}
        if seen[-1] is None:
            head["content-length"] = str(size)
            def body():
                for _ in range(count):
                    yield chunk
                if fault != "truncated":
                    yield (b"z" * extra if fault == "checksum" else chunk[:extra])
            return Response(200, head, body())
        assert headers["If-Range"] == '"fixture-etag"'
        if seen[-1] == f"bytes={size}-":
            r = json_response(416, {"detail": {"code": "byte_range_unsatisfiable"}})
            r.headers["content-range"] = f"bytes */{size + (fault == 'range416')}"
            return r
        n, lo = (1024, 0) if seen[-1] == "bytes=0-1023" else (4096, size - 4096)
        head.update({"content-range": f"bytes {lo}-{lo+n-1}/{size}", "content-length": str(n)})
        if fault == "etag":
            head["etag"] = '"changed"'
        return Response(206, head, (b"k" * n if fault == "suffix" and lo else chunk[:n],))

    r = client.call("verify-export", quote=QUOTE, size=size, digest=expected.hexdigest(),
                    env=env(), session=api_responses(request), token_source=token)
    if fault == "none":
        assert r["sha256"] == expected.hexdigest() and (r["start_range"], r["suffix_range"], r["invalid_range"]) == (206, 206, 416)
        assert seen == [None, "bytes=0-1023", "bytes=-4096", f"bytes={size}-"]
    else:
        assert r["state"] == "held" and r["reason"].startswith("export_")


def setup_env(**more):
    return env(**{"LV_APPROVED_DEV_SUBSCRIPTION": SUBSCRIPTION, "LV_APPROVED_DEV_TENANT": TENANT,
                  "LV_APPROVED_RG_ID": RG, "LV_APPROVED_TABLE_ID":
                  f"{RG}/providers/Microsoft.Storage/storageAccounts/{ACCOUNT}/tableServices/default/tables/{TABLE}",
                  "AZURE_STORAGE_ACCOUNT": ACCOUNT, "AZURE_JOBS_TABLE": TABLE, "AZURE_CLIENT_ID": uid(106),
                  "ENABLE_V50_LONG_VIDEO_SETUP": "true", "PROJECT_OIDC_ISSUER": ISSUER,
                  "PROJECT_OIDC_JWKS_URL": f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys",
                  "PROJECT_OIDC_AUDIENCE": AUDIENCE, **more})


@pytest.mark.parametrize("change", [
    {"AZURE_STORAGE_ACCOUNT": "sttextvideo1794671698", "AZURE_JOBS_TABLE": "VideoJobs"},
    {"AZURE_JOBS_TABLE": f"LvJobsF{RUN}"}, {"LV_APPROVED_DEV_TENANT": uid(999)},
    {"LV_APPROVED_DEV_SUBSCRIPTION": uid(999)}, {"LV_APPROVED_TABLE_ID": RG},
])
def test_setup_rejects_wrong_binding(change):
    with pytest.raises(setup.SetupRefused):
        setup.target(setup_env(**change))


def test_actual_setup_end_to_end_with_signed_dummy_identities(monkeypatch):
    from finance_controls import PARTITION, scope_key

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    def digest(sub):
        return sha256(f"{ISSUER}|{sub}".encode()).hexdigest()
    configuration = setup_env(LV_ADMIN_DIGESTS=",".join(map(digest, ("alice", "bob"))))
    for name in ("PROJECT_OIDC_ISSUER", "PROJECT_OIDC_JWKS_URL", "PROJECT_OIDC_AUDIENCE"):
        monkeypatch.setenv(name, configuration[name])
    monkeypatch.setattr(project_oidc.CACHE, "get", lambda *_: key.public_key())

    def signed(config, role):
        subject = "owner" if role == "owner" else config["test_admin"]
        now = int(datetime.now(timezone.utc).timestamp())
        return jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "tid": TENANT, "sub": subject, "scp": "access_as_user",
                           "iat": now, "exp": now + 60}, key, algorithm="RS256", headers={"kid": "dummy-key"})

    table = MemTable()
    args = SimpleNamespace(enrollment=uid(107), project_name="Dev Test")
    def do(verb, admin):
        return setup.run(verb, args, table=table, env={**configuration, "test_admin": admin}, token_source=signed)
    proposed = do("enroll-propose", "alice")
    assert proposed["status"] == "proposed"
    from first_user_onboarding import OnboardingBlocked
    with pytest.raises(OnboardingBlocked):
        do("enroll-approve", "alice")
    assert do("enroll-approve", "bob")["status"] == "approved"
    owner = do("enroll-execute", "alice")
    assert owner["status"] == "onboarded" and owner["project_id"] == proposed["project_id"]
    args.project, args.cents, args.seconds = owner["project_id"], 600, 60
    setup_done = do("limits", "alice")
    assert setup_done["rows"] == ["created"] * 3 and setup_done["owner_id"] == owner["user_id"]
    assert do("limits", "alice")["rows"] == ["existing"] * 3
    table.rows[(PARTITION, scope_key())]["ceilingCents"] = 1000
    with pytest.raises(setup.SetupRefused, match="existing_limit_inconsistent"):
        do("limits", "alice")


@pytest.mark.parametrize(("fault", "reason"), [
    (None, None), ("client", "dev_delegated_identity_unavailable"),
    ("scope", "dev_delegated_identity_unavailable"), ("expired", "dev_delegated_identity_unavailable"),
    ("object", "wrong_dev_object"), ("subject", "wrong_dev_subject"),
    ("tenant", "wrong_dev_tenant"), ("refresh", "dev_delegated_identity_unavailable"),
    ("provider", "dev_delegated_identity_unavailable"),
])
def test_native_signin_verified_in_process_without_persistent_cache(monkeypatch, tmp_path, fault, reason):
    import msal

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AZURE_CONFIG_DIR", str(tmp_path / "do-not-use"))
    started = []
    subject, obj, azp = "approved-dev-owner", uid(301), uid(302)
    approved = sha256(f"{ISSUER}|{subject}".encode()).hexdigest()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(datetime.now(timezone.utc).timestamp())
    bearer = jwt.encode({
        "iss": ISSUER, "aud": AUDIENCE, "tid": TENANT, "sub": "foreign" if fault == "subject" else subject,
        "oid": uid(201) if fault == "object" else obj, "azp": uid(202) if fault == "client" else azp,
        "scp": "not_access_as_user" if fault == "scope" else "other access_as_user",
        "iat": now - 600, "exp": now - 300 if fault == "expired" else now + 180,
    }, key, algorithm="RS256", headers={"kid": "dummy-key"})
    monkeypatch.setenv("PROJECT_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("PROJECT_OIDC_JWKS_URL", f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys")
    monkeypatch.setenv("PROJECT_OIDC_AUDIENCE", AUDIENCE)
    monkeypatch.setattr(project_oidc.CACHE, "get", lambda *_: key.public_key())

    class DevNative:
        def __init__(self, client, **kwargs):
            assert client == azp and kwargs.pop("authority") == f"https://login.microsoftonline.com/{TENANT}"
            assert type(kwargs.pop("token_cache")) is msal.TokenCache
            assert kwargs.pop("http_cache") == {}
            assert kwargs.pop("exclude_scopes") == ["offline_access"]
            assert kwargs == {f"enable_broker_on_{os}": False for os in ("windows", "mac", "linux", "wsl")} | {
                "enable_pii_log": False
            }
            started.append(True)

        def acquire_token_interactive(self, **kwargs):
            assert kwargs == {"scopes": [f"api://{AUDIENCE}/access_as_user"], "prompt": "login"}
            if fault == "provider":
                raise RuntimeError("dummy provider text " + bearer)
            if fault == "refresh":
                return {"access_token": bearer, "refresh_token": "dummy-must-not-use"}
            return {"access_token": bearer}

    monkeypatch.setattr(msal, "PublicClientApplication", DevNative)
    config = env(LV_OWNER_ENTRA_OBJECT_ID=obj, LV_OWNER_SUBJECT_DIGEST=approved, LV_APPROVED_NATIVE_CLIENT_ID=azp,
                 LV_APPROVED_DEV_TENANT=uid(203) if fault == "tenant" else TENANT)
    if reason:
        with pytest.raises(identity.LocalIdentityRefused) as e:
            identity.delegated_token(config, "owner")
        assert str(e.value) == reason and bearer not in str(e.value)
    else:
        assert identity.delegated_token(config, "owner") == bearer
    assert bool(started) is (fault != "tenant")
    assert not list(tmp_path.iterdir())


def test_role_receipt_only_releases_digest(monkeypatch, capsys):
    def acquire(_env, role, require_subject):
        assert role == "admin" and require_subject is False
        return "dummy-must-not-print", "b" * 64
    monkeypatch.setattr(identity, "_acquire", acquire)
    assert identity.main(["admin"]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out) == {"role": "admin", "subject_digest": "b" * 64}
    assert result.err == ""


def test_setup_refuses_same_admin_owner_object_before_connections():
    with pytest.raises(setup.SetupRefused, match="distinct_admin_owner_required"):
        setup.run("limits", SimpleNamespace(), env=setup_env(LV_ADMIN_ENTRA_OBJECT_ID=uid(500),
                                                             LV_OWNER_ENTRA_OBJECT_ID=uid(500)),
                  token_source=never)
