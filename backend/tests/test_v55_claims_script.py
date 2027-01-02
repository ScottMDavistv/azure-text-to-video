"""R208: sign_in_claims.ps1, really run in PowerShell against a stand-in for ``az``. Skipped where there is no PowerShell."""
import json
import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "frontend" / "sign-in-check" / "sign_in_claims.ps1"
PWSH = os.environ.get("PWSH") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not PWSH or os.name == "nt", reason="no PowerShell here")
STUDIO, LEDGER = "a5a09b74-aead-455f-9de7-9b844c8a8465", "b84822b9-6591-453f-ab57-3732c37f0af0"
AZ = '''
import json, os, sys
path, a = os.environ["AZ_STATE"], sys.argv[1:]
assert not any(c in x for x in a for c in "()[]&"), a            # they break az on Windows
st = json.load(open(path))
def save():
    json.dump(st, open(path, "w"))
if a[:2] == ["account", "show"]:
    print(json.dumps({"tenantId": st["tenant"]}))
elif a[:3] == ["ad", "app", "show"]:
    x = st["apps"][a[a.index("--id") + 1]]
    print(json.dumps({"id": x["id"], "appId": x["appId"]}))
elif a[0] == "rest":
    app = next(x for x in st["apps"].values() if a[a.index("--url") + 1] == "https://graph.microsoft.com/v1.0/applications/" + x["id"])
    if a[a.index("--method") + 1] == "get":
        st["reads"] += 1
        if st["other"] and st["other"][0] == st["reads"]:        # somebody else changes the Studio API just before this read
            list(st["apps"].values())[st["other"][1]]["optionalClaims"]["idToken"].append({"name": "theirs", "source": None, "essential": False, "additionalProperties": []})
        save()
        show = json.loads(json.dumps(app))
        if isinstance(show.get("optionalClaims"), dict):             # as the real Graph answered on Jan 1, 2027: a fourth, empty list beside every claim
            show["optionalClaims"].setdefault("kerberosTicket", st["fourth"])
        print(json.dumps(show))
    else:
        claims = json.load(open(a[a.index("--body") + 1][1:], encoding="utf-8"))["optionalClaims"]
        st["writes"] += 1
        if st["lose"] == "an ID-token claim":
            claims["idToken"] = claims["idToken"][:-1]
        elif st["lose"] == "a SAML claim":
            claims["saml2Token"] = claims["saml2Token"][:-1]
        elif st["lose"] == "an extra property":
            for c in claims["accessToken"]:
                c["additionalProperties"] = []
        elif st["lose"] == "the answer":
            app["optionalClaims"] = claims
            save()
            sys.exit(1)
        app["optionalClaims"] = claims
        save()
else:
    sys.exit("unexpected: " + repr(a))
'''
ID = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]


def claim(name, *more):
    return {"name": name, "source": None, "essential": False, "additionalProperties": list(more)}


def state(**over):
    have = {"idToken": [claim("email"), claim("groups", "sam_account_name", "emit_as_roles")],
            "accessToken": [claim("ipaddr"), claim("groups", "dns_domain_and_sam_account_name")], "saml2Token": [claim("a"), claim("b")]}
    return {"tenant": "773e9051-c546-4b75-9432-90f4f8242660", "writes": 0, "reads": 0, "other": None, "lose": None, "fourth": [], "apps": {
        STUDIO: {"id": ID[0], "appId": STUDIO, "api": {"requestedAccessTokenVersion": 2}, "optionalClaims": have},
        LEDGER: {"id": ID[1], "appId": LEDGER, "api": {"requestedAccessTokenVersion": 2}, "optionalClaims": None}}, **over}


class Shell:
    def __init__(self, at):
        self.at = at
        az = at / "az"
        az.write_text(f"#!{sys.executable}\n{AZ}")
        az.chmod(0o755)

    def __call__(self, before, *flags):
        (self.at / "state.json").write_text(json.dumps({**before, "reads": 0}))
        got = subprocess.run([PWSH, "-NoLogo", "-NoProfile", "-File", str(SCRIPT), *flags], capture_output=True, text=True, timeout=120, check=False, cwd=self.at,
                             env={**os.environ, "PATH": f"{self.at}{os.pathsep}{os.environ['PATH']}", "AZ_STATE": str(self.at / "state.json"), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1"})
        return got.returncode, json.loads((self.at / "state.json").read_text()), got.stdout + got.stderr

    def file(self, kind):
        """The newest file of this kind and its hash."""
        path = sorted(self.at.glob(f"r208-claims-{kind}-*.json"))[-1]
        return str(path), sha256(path.read_bytes()).hexdigest()

    def apply(self, before, baseline=None):
        if baseline is None:
            assert self({**before, "other": None})[0] == 0
            baseline = self.file("baseline")
        return self({**before, "writes": 0}, "-Apply", "-Baseline", baseline[0], "-Sha256", baseline[1], "-NobodyElse")

    def undo(self, before, receipt=None):
        receipt = receipt or self.file("receipt")
        return self({**before, "writes": 0}, "-Undo", "-Receipt", receipt[0], "-Sha256", receipt[1], "-NobodyElse")


@pytest.fixture
def run(tmp_path):
    return Shell(tmp_path)


def names(st, app, kind="accessToken"):
    return [c["name"] for c in (st["apps"][app]["optionalClaims"] or {}).get(kind, [])]


def claims(st):
    return {k: v["optionalClaims"] for k, v in st["apps"].items()}


def test_a_dry_run_changes_nothing_then_apply_adds_two_and_undo_takes_them_out(run):
    code, st, said = run(state())
    assert code == 0 and st["writes"] == 0 and claims(st) == claims(state()) and run.file("baseline")[1] in said
    code, st, said = run.apply(state())
    assert code == 0 and st["writes"] == 2 and said.count("changed and read back") == 2 and run.file("receipt")[1] in said
    assert names(st, STUDIO) == ["ipaddr", "groups", "auth_time", "amr"] and names(st, LEDGER) == ["auth_time", "amr"]
    was, now = state()["apps"][STUDIO]["optionalClaims"], st["apps"][STUDIO]["optionalClaims"]
    assert (now["idToken"], now["saml2Token"], now["accessToken"][:2]) == (was["idToken"], was["saml2Token"], was["accessToken"])
    kept = json.loads(Path(run.file("receipt")[0]).read_text())["apps"]["Studio API"]
    assert kept["before"] == was and kept["after"] == now and kept["added"] == ["auth_time", "amr"] and kept["state"] == "changed"
    notes = sorted(run.at.glob("r208-claims-write-*.json"))
    assert [json.loads(n.read_text())["app"] for n in notes] == ["Studio API", "Ledger writer"] and all(n.stat().st_mode & 0o222 == 0 for n in notes)
    assert "Both apps read once more: as decided" in said and json.loads(Path(run.file("receipt")[0]).read_text())["pair"]
    first = run.file("receipt")
    code, again, said = run.apply(st)
    assert code == 0 and again["writes"] == 0 and said.count("already so") == 2
    code, back, _ = run.undo(st, first)
    assert code == 0 and back["apps"][STUDIO]["optionalClaims"] == was and names(back, LEDGER) == []


def test_undo_never_takes_out_what_was_there_before(run):
    before = state()
    before["apps"][STUDIO]["optionalClaims"]["accessToken"].append(claim("amr"))
    code, st, _ = run.apply(before)
    assert code == 0 and names(st, STUDIO) == ["ipaddr", "groups", "amr", "auth_time"]
    code, back, _ = run.undo(st)
    assert code == 0 and names(back, STUDIO) == ["ipaddr", "groups", "amr"] and names(back, LEDGER) == []


def test_undo_stops_when_anything_differs_from_its_receipt(run):
    code, st, _ = run.apply(state())
    st["apps"][LEDGER]["optionalClaims"]["accessToken"].append(claim("theirs"))
    code, back, said = run.undo(st)
    assert code != 0 and back["writes"] == 0 and "not as the receipt left it" in said


@pytest.mark.parametrize("broken", [
    lambda a: a.pop("optionalClaims"), lambda a: a["optionalClaims"].pop("saml2Token"), lambda a: a["optionalClaims"].update(idToken=None), lambda a: a["optionalClaims"].update(new=[]),
    lambda a: a["optionalClaims"]["idToken"][0].pop("additionalProperties"), lambda a: a["optionalClaims"]["idToken"][0].update(essential=None),
    lambda a: a["optionalClaims"]["idToken"].append(claim("email")), lambda a: a.update(id=ID[1]), lambda a: a["api"].update(requestedAccessTokenVersion=None)])
def test_an_incomplete_read_writes_nothing(run, broken):
    assert run(state())[0] == 0
    baseline, st = run.file("baseline"), state()
    broken(st["apps"][STUDIO])
    code, after, _ = run.apply(st, baseline)
    assert code != 0 and after["writes"] == 0
    assert run(st)[0] != 0


@pytest.mark.parametrize("read, app, writes", [(1, 0, 0), (2, 1, 0), (3, 0, 0), (4, 1, 0), (6, 0, 1), (7, 1, 1), (9, 0, 2), (10, 1, 2)])
def test_a_change_by_somebody_else_stops_before_the_write(run, read, app, writes):
    """Reads of -Apply: 1 and 2 decide, 3 and 4 are both apps right before the first write, 5 reads it back, 6 and 7 are both apps
    right before the second, 8 reads it back, 9 and 10 are the whole pair at the end."""
    before = state()
    before["apps"][LEDGER]["optionalClaims"] = {"idToken": [], "accessToken": [], "saml2Token": []}
    assert run(before)[0] == 0
    code, st, said = run.apply({**before, "other": [read, app]}, run.file("baseline"))
    assert code != 0 and st["writes"] == writes and "as decided" not in said and "theirs" in names(st, [STUDIO, LEDGER][app], "idToken")


@pytest.mark.parametrize("lose", ["an ID-token claim", "a SAML claim", "an extra property"])
def test_a_write_that_loses_anything_is_never_called_read_back(run, lose):
    code, st, said = run.apply(state(lose=lose))
    assert code != 0 and st["writes"] == 1 and "changed and read back" not in said and "does not match" in said
    kept = json.loads(Path(run.file("receipt")[0]).read_text())["apps"]
    assert kept["Studio API"]["state"] == "different after the write" and kept["Studio API"]["before"] == state()["apps"][STUDIO]["optionalClaims"] and kept["Ledger writer"]["state"] == "planned"
    code, back, _ = run.undo({**st, "lose": None})
    assert code != 0 and back["writes"] == 0                            # nothing is repaired by itself


def test_a_lost_answer_stops_with_a_receipt_that_says_so(run):
    code, st, _ = run.apply(state(lose="the answer"))
    assert code != 0 and st["writes"] == 1
    assert json.loads(Path(run.file("receipt")[0]).read_text())["apps"]["Studio API"]["state"] == "writing, end not known"
    code, back, said = run.undo({**st, "lose": None})
    assert code != 0 and back["writes"] == 0 and "how that write ended" in said


def test_only_the_approved_file_is_used(run):
    assert run(state())[0] == 0
    path, _ = run.file("baseline")
    for flags in (["-Apply"], ["-Undo"], ["-Apply", "-Baseline", path], ["-Apply", "-Baseline", path, "-Sha256", "0" * 64, "-NobodyElse"], ["-Apply", "-Baseline", path, "-Sha256", run.file("baseline")[1]], ["-Undo", "-Receipt", path, "-Sha256", run.file("baseline")[1], "-NobodyElse"], ["-Apply", "-Undo"]):
        code, st, _ = run(state(), *flags)
        assert code != 0 and st["writes"] == 0, flags


@pytest.mark.parametrize("before", [state(tenant="00000000-0000-4000-8000-000000000001")])
def test_another_tenant_stops_before_any_write(run, before):
    code, st, _ = run(before)
    assert code != 0 and st["writes"] == 0


def test_after_a_stop_in_between_a_new_look_finishes_only_what_is_missing(run):
    """January 1, 2027, live: the first app had its two claims, the script stopped at the unknown fourth list, the second app was untouched."""
    half = state()
    half["apps"][STUDIO]["optionalClaims"] = {"accessToken": [claim("auth_time"), claim("amr")], "idToken": [], "saml2Token": []}
    code, st, said = run.apply(half)
    assert code == 0 and st["writes"] == 1 and "Studio API : already so" in said and "Ledger writer : changed and read back" in said and "Both apps read once more: as decided" in said
    assert claims(st)[STUDIO] == claims(half)[STUDIO] and names(st, LEDGER) == ["auth_time", "amr"]
    code, back, _ = run.undo(st)
    assert code == 0 and names(back, STUDIO) == ["auth_time", "amr"] and names(back, LEDGER) == []       # only what this receipt added


@pytest.mark.parametrize("fourth", [[claim("groups", "cloud_only_group_sids")], None, {}, "", 0])
def test_a_fourth_list_that_is_not_empty_writes_nothing(run, fourth):
    assert run(state())[0] == 0
    baseline = run.file("baseline")
    code, st, said = run.apply(state(fourth=fourth), baseline)
    assert code != 0 and st["writes"] == 0 and "kerberosTicket is not empty" in said
    assert run(state(fourth=fourth))[0] != 0
