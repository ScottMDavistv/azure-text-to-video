"""R258: old_entries.ps1, really run in PowerShell against a stand-in for ``az``. It is never run against Azure by a test."""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "r55" / "keys" / "old_entries.ps1"
PWSH = os.environ.get("PWSH") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not PWSH or os.name == "nt", reason="no PowerShell here")
SUB, VAULT = "41fbffdc-1793-44f9-b70f-220ea8a9bc6c", "kv-vr-prod-41fbffdc"
RG = f"/subscriptions/{SUB}/resourceGroups/rg-video-render-prod-foundation/providers"
VID = f"{RG}/Microsoft.KeyVault/vaults/{VAULT}"
READER = "4633458b-17de-408a-b874-0445c86b69e6"
OLD = {"fal-render": "id-v501-prod-render", "fal-billing-read": "id-v501-prod-settlement", "fal-requests-read": "id-v501-prod-settlement", "team-fal-render": "id-vr-prod-lane-long"}
NOW = {"teams-fal-happy-render": "id-vr-prod-lane-long", "team-fal-billing-read": "id-vr-prod-ledger-collector", "team-fal-requests-read": "id-vr-prod-ledger-collector", "fal-adopter-read": "id-vr-prod-lv-adopter"}
WHO = {n: f"00000000-0000-4000-8000-{i:012d}" for i, n in enumerate(sorted({*OLD.values(), *NOW.values()}), 1)}
AZ = '''
import json, os, sys
path, a = os.environ["AZ_STATE"], sys.argv[1:]
assert not any(c in x for x in a for c in "()&|<>^%\\"'"), a
st = json.load(open(path))
arg = lambda k: a[a.index(k) + 1]
def done(x=None, write=None):
    if write:
        st["writes"].append(write)
        if st["lose"] == len(st["writes"]):
            json.dump(st, open(path, "w")); sys.exit(1)
    json.dump(st, open(path, "w"))
    if x is not None: print(json.dumps(x))
    sys.exit(0)
if a[:2] == ["account", "show"]: done({"id": arg("--subscription")})
if a[:2] == ["resource", "list"]: done([{"id": k, "name": k.split("/")[-1]} for k in st["arm"] if ("/" + arg("--resource-type") + "/").lower() in k.lower() and not k.endswith(("/executions", "/revisions"))])
if a[:3] == ["role", "assignment", "list"]:
    s = arg("--scope")
    if st["late"] and st["writes"] and "--include-inherited" not in a:
        st["late"] -= 1; done(st["before"])
    done([r for r in st["rights"] if r["scope"] == s or ("--include-inherited" in a and s.startswith(r["scope"] + "/"))])
if a[:3] == ["role", "assignment", "delete"]:
    st["before"] = [r for r in st["rights"] if r["id"] == arg("--ids")]
    if not st["ignore"]: st["rights"] = [r for r in st["rights"] if r["id"] != arg("--ids")]
    done(write=["right-", arg("--ids").split("/")[-1]])
if a[:3] == ["role", "assignment", "create"]:
    st["rights"].append({"id": arg("--scope") + "/r/new", "scope": arg("--scope"), "principalId": arg("--assignee-object-id"), "principalType": arg("--assignee-principal-type"),
                         "roleDefinitionId": "/x/" + arg("--role"), "roleDefinitionName": "Key Vault Secrets User"})
    done({}, write=["right+", arg("--scope").split("/")[-1]])
if a[:2] == ["keyvault", "secret"]:
    if not st["open"]: sys.exit("no network")
    pre = st["vid"] + "/secrets/"
    if a[2] == "list": done([k[len(pre):] for k in st["arm"] if k.startswith(pre)])
    if a[2] == "list-deleted": done(sorted(st["deleted"]))
    n = arg("--name")
    if a[2] == "delete": st["deleted"][n] = st["arm"].pop(pre + n); done("x", write=["delete", n])
    if a[2] == "recover": st["arm"][pre + n] = st["deleted"].pop(n); done("x", write=["recover", n])
if a[0] == "rest":
    url = arg("--url").replace("https://management.azure.com", "").partition("?")[0]
    if url not in st["arm"]: sys.exit("404")
    if arg("--method") == "get": done(st["arm"][url])
    if arg("--method") == "patch":
        body = json.load(open(arg("--body")[1:], encoding="utf-8"))
        assert body == {"properties": {"attributes": {"enabled": body["properties"]["attributes"]["enabled"]}}}
        st["arm"][url]["properties"]["attributes"]["enabled"] = body["properties"]["attributes"]["enabled"]
        done({}, write=["enabled=" + str(body["properties"]["attributes"]["enabled"]), url.split("/")[-1]])
sys.exit("unexpected: " + repr(a))
'''


def program(kind, name, env, trigger="Schedule", runs=()):
    at = f"{RG}/Microsoft.App/{kind}/{name}"
    return {at: {"id": at, "properties": {"configuration": {"triggerType": trigger}, "template": {"containers": [{"name": "x", "env": [{"name": k, "value": v} for k, v in env.items()]}]}}},
            **({at + "/executions": {"value": [{"properties": {"status": s}} for s in runs]}} if trigger == "Manual" and kind == "jobs" else {}),
            **({at + "/revisions": {"value": [{"properties": {"active": False, "template": {"containers": [{"env": [{"name": "X", "value": "fal-render"}]}]}}}]}} if kind == "containerApps" else {})}


def state():
    v = "a" * 32
    arm = {VID: {"properties": {"enableRbacAuthorization": True, "enableSoftDelete": True}}}
    for n in (*OLD, *NOW):
        arm[f"{VID}/secrets/{n}"] = {"name": n, "properties": {"secretUriWithVersion": f"https://{VAULT}.vault.azure.net/secrets/{n}/{v}", "attributes": {"enabled": True, "updated": int(time.time()) - 200_000}}}
    for n, p in WHO.items():
        arm[f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/{n}"] = {"properties": {"principalId": p}}
    arm |= program("jobs", "job-r184-lane-long", {"STUDIO_FAL_VAULT_NAME": VAULT, "STUDIO_FAL_RENDER_SECRET_NAME": "teams-fal-happy-render", "STUDIO_FAL_RENDER_SECRET_VERSION": v})
    arm |= program("jobs", "job-r184-collector", {"STUDIO_FAL_VAULT_NAME": VAULT, "STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "team-fal-billing-read", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": v,
                                                "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "team-fal-requests-read", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION": v})
    arm |= program("jobs", "job-v44-fal-render-441208ae0001", {"STUDIO_FAL_VAULT_NAME": "kv-v43-7adb5497afca", "STUDIO_FAL_RENDER_SECRET_VERSION": v})       # the older vault is not ours to judge
    arm |= program("containerApps", "ca-vr-prod-api", {"A": "b"})
    for j in ("job-v501-prod-render", "job-v501-prod-settlement", "job-r51-api-probe"):
        arm |= program("jobs", j, {}, "Manual", ["Succeeded", "Failed"])
    rights = [{"id": f"{VID}/secrets/{n}/r/{i}", "scope": f"{VID}/secrets/{n}", "principalId": WHO[w], "principalType": "ServicePrincipal", "roleDefinitionId": "/x/" + READER,
               "roleDefinitionName": "Key Vault Secrets User"} for i, (n, w) in enumerate((OLD | NOW).items())]
    for role, acts in {"owner": [], "ours": ["Microsoft.KeyVault/vaults/secrets/*"], "almost": ["Microsoft.KeyVault/vaults/secrets/readMetadata/action"]}.items():
        arm["/x/" + role] = {"properties": {"permissions": [{"actions": ["*"], "dataActions": acts, "notDataActions": []}]}}
    rights.append({"id": "/sub/r/9", "scope": f"/subscriptions/{SUB}", "principalId": "00000000-0000-4000-8000-0000000000dd", "principalType": "User", "roleDefinitionId": "/x/owner", "roleDefinitionName": "Owner"})
    return {"arm": arm, "rights": rights, "writes": [], "deleted": {}, "open": False, "lose": 0, "ignore": False, "late": 0, "before": [], "vid": VID}


class Shell:
    def __init__(self, at):
        self.at = at
        (at / "az").write_text(f"#!{sys.executable} -IS\n{AZ}")
        (at / "az").chmod(0o755)

    def __call__(self, st, step, *flags):
        (self.at / "state.json").write_text(json.dumps({**st, "writes": []}))
        got = subprocess.run([PWSH, "-NoLogo", "-NoProfile", "-File", str(SCRIPT), "-Step", step, *flags], capture_output=True, text=True, timeout=180, check=False, cwd=self.at,
                             env={**os.environ, "PATH": f"{self.at}{os.pathsep}{os.environ['PATH']}", "AZ_STATE": str(self.at / "state.json"), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "R258_TEST": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        return got.returncode, json.loads((self.at / "state.json").read_text()), got.stdout + got.stderr

    def file(self, step, kind):
        path = sorted(self.at.glob(f"r258-{step}-{kind}-*.json"))[-1]
        return ["-Plan", str(path), "-Sha256", sha256(path.read_bytes()).hexdigest()]

    def apply(self, st, step, plan=None):
        if plan is None:
            code, same, said = self(st, step)
            assert code == 0 and same["writes"] == [] and "nothing was changed" in said, said
            plan = self.file(step, "plan")
        return self(st, step, "-Apply", "-LedgerStopped", *plan)


@pytest.fixture
def run(tmp_path):
    return Shell(tmp_path)


def secret(st, n):
    return st["arm"][f"{VID}/secrets/{n}"]


def test_the_three_steps_in_order_and_each_way_back(run):
    first = state()
    code, st, said = run.apply(first, "rights")
    assert code == 0, said
    assert [w[0] for w in st["writes"]] == ["right-"] * 4 and {r["scope"].split("/")[-1] for r in st["rights"]} == {*NOW, SUB}
    receipt = run.file("rights", "receipt")
    code, back, _ = run({**st, "writes": []}, "rights", "-Undo", *receipt)
    assert code == 0 and sorted((r["scope"], r["principalId"]) for r in back["rights"]) == sorted((r["scope"], r["principalId"]) for r in first["rights"])
    assert run(first, "off")[0] != 0                                               # the order holds: still readable
    code, st, said = run.apply(st, "off")
    assert code == 0 and [secret(st, n)["properties"]["attributes"]["enabled"] for n in (*OLD, *NOW)] == [False] * 4 + [True] * 4, said
    code, back, _ = run(st, "off", "-Undo", *run.file("off", "receipt"))
    assert code == 0 and all(secret(back, n)["properties"]["attributes"]["enabled"] for n in OLD)
    code, same, said = run.apply(st, "delete")
    assert code != 0 and same["writes"] == [] and not same["deleted"]               # the vault cannot be reached from here
    code, gone, said = run.apply({**st, "open": True}, "delete")
    assert code == 0 and sorted(gone["deleted"]) == sorted(OLD) and all(f"{VID}/secrets/{n}" in gone["arm"] for n in NOW), said
    code, back, said = run(gone, "delete", "-Undo", *run.file("delete", "receipt"))
    assert code == 0 and not back["deleted"] and all(f"{VID}/secrets/{n}" in back["arm"] for n in OLD), said


def _job(st, name):
    return st["arm"][f"{RG}/Microsoft.App/jobs/{name}"]["properties"]


def _env(st, name, drop=None, **over):
    c = _job(st, name)["template"]["containers"][0]
    c["env"] = [e for e in c["env"] if e["name"] != drop] + [{"name": k, "value": v} for k, v in over.items()]


def _reader(st, **over):
    st["rights"].append({**st["rights"][0], "id": "/more", **over})


REVS = f"{RG}/Microsoft.App/containerApps/ca-vr-prod-api/revisions"


def _revision(st):
    st["arm"][REVS]["value"][0]["properties"]["active"] = True


def test_azure_may_show_the_old_list_for_some_seconds(run):
    code, st, said = run.apply({**state(), "late": 3}, "rights")
    assert code == 0 and [w[0] for w in st["writes"]] == ["right-"] * 4, said


def test_a_wider_role_that_cannot_read_values_does_not_stop_it(run):
    st = state()
    _reader(st, scope=VID, roleDefinitionId="/x/almost", roleDefinitionName="Key Vault Something")
    assert run(st, "rights")[0] == 0


@pytest.mark.parametrize("break_it, word", [
    (lambda s: _env(s, "job-r184-lane-long", drop="STUDIO_FAL_RENDER_SECRET_NAME"), "would use an old entry"),
    (lambda s: _env(s, "job-r184-collector", OTHER="fal-billing-read"), "still names"),
    (lambda s: _job(s, "job-r184-lane-long")["configuration"].update(secrets=[{"name": "k", "keyVaultUrl": f"https://{VAULT}.vault.azure.net/secrets/team-fal-render"}]), "still uses"),
    (lambda s: _job(s, "job-v501-prod-render")["configuration"].update(triggerType="Schedule"), "can start by itself"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-r51-api-probe/executions"]["value"].append({"properties": {"status": "Running"}}), "not over"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-r51-api-probe/executions"].update(nextLink="https://x"), "not complete"),
    (lambda s: _reader(s, principalId=WHO["id-vr-prod-lv-adopter"]), "readers are not exactly"),
    (lambda s: _reader(s, principalId="00000000-0000-4000-8000-0000000000ff"), "readers are not exactly"),
    (lambda s: _reader(s, scope=VID, roleDefinitionId="/x/ours", roleDefinitionName="Our own role"), "wider scope"),
    (lambda s: _reader(s, scope=f"/subscriptions/{SUB}", roleDefinitionId="/x/ours", principalType="Group"), "wider scope"),
    (lambda s: _revision(s), "still names"),
    (lambda s: s["arm"][REVS].update(nextLink="https://x"), "not complete"),
    (lambda s: s["rights"][0].update(roleDefinitionId="/x/b86a8fe4-44ce-4948-aee5-eccb2c155cd7"), "readers are not exactly"),
    (lambda s: secret(s, "teams-fal-happy-render")["properties"]["attributes"].update(enabled=False), "not switched on"),
    (lambda s: s["rights"].remove(next(r for r in s["rights"] if r["scope"].endswith("fal-adopter-read"))), "cannot read it"),
    (lambda s: s["arm"].pop(f"{VID}/secrets/fal-render"), "failed"),
    (lambda s: s["arm"][VID]["properties"].update(enableSoftDelete=False), "soft delete")])
def test_any_other_fact_than_the_known_ones_stops_before_a_change(run, break_it, word):
    st = state()
    assert run(st, "rights")[0] == 0
    plan = run.file("rights", "plan")
    break_it(st)
    code, same, said = run(st, "rights")
    assert code != 0 and same["writes"] == [] and word in said, said
    code, same, _ = run.apply(st, "rights", plan)
    assert code != 0 and same["writes"] == []


def test_a_small_difference_from_the_reviewed_plan_stops_it(run):
    st = state()
    assert run(st, "rights")[0] == 0
    plan = run.file("rights", "plan")
    secret(st, "team-fal-billing-read")["properties"]["secretUriWithVersion"] = "https://x/" + "b" * 32
    code, same, said = run.apply(st, "rights", plan)
    assert code != 0 and same["writes"] == [] and "differs from the reviewed plan" in said


@pytest.mark.parametrize("lose", [1, 3])
def test_a_lost_answer_stops_with_a_receipt_that_says_so_and_nothing_is_repeated(run, lose):
    code, st, _ = run.apply({**state(), "lose": lose}, "rights")
    assert code != 0 and len(st["writes"]) == lose
    path = run.file("rights", "receipt")
    states = [t["state"] for t in json.loads(Path(path[1]).read_text())["todo"]]
    assert states == ["done"] * (lose - 1) + ["sent, end not known"] + ["planned"] * (4 - lose)
    code, same, _ = run({**st, "lose": 0}, "rights", "-Undo", *path)
    assert code != 0 and same["writes"] == []


def test_a_change_that_azure_did_not_make_is_never_called_done(run):
    code, st, said = run.apply({**state(), "ignore": True}, "rights")
    assert code != 0 and len(st["writes"]) == 1 and "does not match" in said


def test_nothing_is_deleted_before_a_full_day_has_passed(run):
    st = run.apply(run.apply(state(), "rights")[1], "off")[1]
    secret(st, "fal-render")["properties"]["attributes"]["updated"] = int(time.time()) - 3600
    code, same, said = run({**st, "open": True}, "delete")
    assert code != 0 and same["writes"] == [] and "less than a full day" in said


def test_only_an_approved_file_and_admins_look_start_a_change(run):
    st = state()
    assert run(st, "rights")[0] == 0
    plan = run.file("rights", "plan")
    for flags in (["-Apply", "-LedgerStopped"], ["-Apply", *plan], ["-Apply", "-LedgerStopped", *plan[:3], "0" * 64], ["-Undo", *plan], ["-Apply", "-Undo", "-LedgerStopped", *plan], plan):
        code, same, _ = run(copy.deepcopy(st), "rights", *flags)
        assert code != 0 and same["writes"] == [], flags
    code, same, _ = run(st, "off", "-Apply", "-LedgerStopped", *plan)
    assert code != 0 and same["writes"] == []


def test_the_script_names_four_entries_to_change_and_never_reads_a_value():
    text = SCRIPT.read_text()
    assert set(re.findall(r"'([a-z-]+)' = 'id-", re.search(r"\$Old = .*", text)[0])) == set(OLD)
    code = text.split("#>", 1)[1]
    assert not re.search(r"secret'?, 'show|secret show|secret download|--value|network-rule|purge|az login", code)
    assert "kv-v43" not in code
