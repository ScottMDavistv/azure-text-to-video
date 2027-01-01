"""R208: sign_in_claims.ps1, really run in PowerShell against a stand-in for ``az``. Skipped where there is no PowerShell."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "frontend" / "sign-in-check" / "sign_in_claims.ps1"
PWSH = os.environ.get("PWSH") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not PWSH or os.name == "nt", reason="no PowerShell here")
STUDIO, LEDGER = "a5a09b74-aead-455f-9de7-9b844c8a8465", "b84822b9-6591-453f-ab57-3732c37f0af0"
AZ = '''
import json, os, sys
path, a = os.environ["AZ_STATE"], sys.argv[1:]
st = json.load(open(path))
if a[:2] == ["account", "show"]:
    print(json.dumps({"tenantId": st["tenant"]}))
elif a[:3] == ["ad", "app", "show"]:
    print(json.dumps(st["apps"][a[a.index("--id") + 1]]))
elif a[0] == "rest" and a[a.index("--method") + 1] == "patch":
    app = next(x for x in st["apps"].values() if a[a.index("--url") + 1].endswith("/applications/" + x["id"]))
    claims = json.load(open(a[a.index("--body") + 1][1:], encoding="utf-8"))["optionalClaims"]
    st["writes"] += 1
    if st["lose"] == "an ID-token claim":
        claims["idToken"] = claims["idToken"][:-1]
    elif st["lose"] == "a SAML claim":
        claims["saml2Token"] = claims["saml2Token"][:-1]
    elif st["lose"] == "an extra property":
        for c in claims["accessToken"]:
            c["additionalProperties"] = []
    app["optionalClaims"] = claims
    json.dump(st, open(path, "w"))
else:
    sys.exit("unexpected: " + repr(a))
'''


def claim(name, *more):
    return {"name": name, "source": None, "essential": False, "additionalProperties": list(more)}


def state(**over):
    have = {"idToken": [claim("email"), claim("groups", "sam_account_name", "emit_as_roles")],
            "accessToken": [claim("ipaddr"), claim("groups", "dns_domain_and_sam_account_name")], "saml2Token": [claim("a"), claim("b")]}
    return {"tenant": "773e9051-c546-4b75-9432-90f4f8242660", "writes": 0, "lose": None, "apps": {
        STUDIO: {"id": "object-1", "appId": STUDIO, "api": {"requestedAccessTokenVersion": 2}, "optionalClaims": have},
        LEDGER: {"id": "object-2", "appId": LEDGER, "api": {"requestedAccessTokenVersion": 2}, "optionalClaims": None}}, **over}


@pytest.fixture
def run(tmp_path):
    az = tmp_path / "az"
    az.write_text(f"#!{sys.executable}\n{AZ}")
    az.chmod(0o755)

    def go(before, *flags):
        (tmp_path / "state.json").write_text(json.dumps(before))
        got = subprocess.run([PWSH, "-NoLogo", "-NoProfile", "-File", str(SCRIPT), *flags], capture_output=True, text=True, timeout=120, check=False,
                             env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "AZ_STATE": str(tmp_path / "state.json"), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"})
        return got.returncode, json.loads((tmp_path / "state.json").read_text()), got.stdout + got.stderr
    return go


def names(st, app, kind="accessToken"):
    return [c["name"] for c in (st["apps"][app]["optionalClaims"] or {}).get(kind, [])]


def test_a_dry_run_changes_nothing_then_apply_adds_two_and_undo_takes_them_out(run):
    code, st, _ = run(state())
    assert code == 0 and st == state()
    code, st, said = run(state(), "-Apply")
    assert code == 0 and st["writes"] == 2 and said.count("changed and read back") == 2
    assert names(st, STUDIO) == ["ipaddr", "groups", "auth_time", "amr"] and names(st, LEDGER) == ["auth_time", "amr"]
    was, now = state()["apps"][STUDIO]["optionalClaims"], st["apps"][STUDIO]["optionalClaims"]
    assert (now["idToken"], now["saml2Token"], now["accessToken"][:2]) == (was["idToken"], was["saml2Token"], was["accessToken"])
    code, again, said = run(st, "-Apply")
    assert code == 0 and again["writes"] == 2 and said.count("already so") == 2
    code, back, _ = run(st, "-Undo")
    assert code == 0 and back["apps"][STUDIO]["optionalClaims"] == was and names(back, LEDGER) == []


@pytest.mark.parametrize("lose", ["an ID-token claim", "a SAML claim", "an extra property"])
def test_a_write_that_loses_anything_is_never_called_read_back(run, lose):
    code, st, said = run(state(lose=lose), "-Apply")
    assert code != 0 and st["writes"] == 1 and "changed and read back" not in said and "does not match" in said


@pytest.mark.parametrize("before", [state(tenant="00000000-0000-4000-8000-000000000001"),
                                    {**state(), "apps": {**state()["apps"], STUDIO: {**state()["apps"][STUDIO], "api": {"requestedAccessTokenVersion": None}}}}])
def test_another_tenant_or_token_version_stops_before_any_write(run, before):
    code, st, _ = run(before, "-Apply")
    assert code != 0 and st["writes"] == 0
