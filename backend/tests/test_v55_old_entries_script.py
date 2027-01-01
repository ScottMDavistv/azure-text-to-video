"""R258: old_entries.ps1, really run in PowerShell against a stand-in for ``az``. It is never run against Azure by a test."""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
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
if st["other"] and len(st["writes"]) == st["other"][0]:           # somebody else changes something after so many writes
    target, st["other"] = st["other"][1], None
    if target == "right": st["rights"].append({**st["rights"][-1], "id": "/more", "scope": st["vid"] + "/secrets/fal-adopter-read", "principalType": "ServicePrincipal"})
    elif target == "program": st["arm"][next(k for k in st["arm"] if k.endswith("/job-r184-lane-long"))]["properties"]["template"]["containers"][0]["image"] = "another"
    else: st["arm"][st["vid"] + "/secrets/" + target]["properties"]["attributes"]["enabled"] ^= True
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
if a[:2] == ["resource", "list"] and "--resource-type" not in a:
    done(st["others"] + [{"id": k, "name": k.split("/")[-1], "type": "Microsoft.App/jobs", "identity": {"userAssignedIdentities": {"/x/" + st["runs_as"][k.split("/")[-1]]: {}}}}
                         for k in st["arm"] if k.split("/")[-1] in st["runs_as"]])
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
    if a[2] == "list-deleted":
        import datetime
        day = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=st["kept"])).isoformat()
        done([[n, "https://x/deletedsecrets/" + n if st["kept"] else None, day] for n in sorted(st["deleted"])] if "," in arg("--query") else sorted(st["deleted"]))
    n = arg("--name")
    if a[2] == "list-versions": done([["https://x/secrets/" + n + "/" + v, on] for v, on in (("b" * 32, True), ("a" * 32, st["arm"][pre + n]["properties"]["attributes"]["enabled"]))])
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


def iso(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def program(kind, name, env, trigger="Schedule", runs=()):
    at = f"{RG}/Microsoft.App/{kind}/{name}"
    return {at: {"id": at, "properties": {"configuration": {"triggerType": trigger}, "template": {"containers": [{"name": "x", "env": [{"name": k, "value": v} for k, v in env.items()]}]}}},
            **({at + "/executions": {"value": [{"properties": {"status": s, "startTime": iso(0)}} for s in runs or ["Succeeded"]]}} if kind == "jobs" else {}),
            **({at + "/revisions": {"value": [{"properties": {"active": False, "template": {"containers": [{"env": [{"name": "X", "value": "fal-render"}]}]}}}]}} if kind == "containerApps" else {})}


def state():
    v = "a" * 32
    arm = {VID: {"properties": {"enableRbacAuthorization": True, "enableSoftDelete": True, "softDeleteRetentionInDays": 90}}}
    for n in (*OLD, *NOW):
        arm[f"{VID}/secrets/{n}"] = {"name": n, "properties": {"secretUriWithVersion": f"https://{VAULT}.vault.azure.net/secrets/{n}/{v}", "attributes": {"enabled": True, "updated": int(time.time()) - 200_000}}}
    for n, p in WHO.items():
        arm[f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/{n}"] = {"properties": {"principalId": p}}
    arm |= program("jobs", "job-r184-lane-long", {"STUDIO_FAL_VAULT_NAME": VAULT, "STUDIO_FAL_RENDER_SECRET_NAME": "teams-fal-happy-render", "STUDIO_FAL_RENDER_SECRET_VERSION": v})
    arm |= program("jobs", "job-r184-collector", {"STUDIO_FAL_VAULT_NAME": VAULT, "STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "team-fal-billing-read", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": v,
                                                "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "team-fal-requests-read", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION": v})
    arm |= program("jobs", "job-r184-adopter", {"STUDIO_FAL_VAULT_NAME": VAULT, "STUDIO_FAL_ADOPTER_SECRET_VERSION": v})
    arm |= program("jobs", "job-v44-fal-render-441208ae0001", {"STUDIO_FAL_VAULT_NAME": "kv-v43-7adb5497afca", "STUDIO_FAL_RENDER_SECRET_VERSION": v})       # the older vault is not ours to judge
    arm |= program("containerApps", "ca-vr-prod-api", {"A": "b"})
    for j in ("job-v501-prod-render", "job-v501-prod-settlement", "job-r51-api-probe"):
        arm |= program("jobs", j, {}, "Manual", ["Succeeded", "Failed"])
    rights = [{"id": f"{VID}/secrets/{n}/r/{i}", "scope": f"{VID}/secrets/{n}", "principalId": WHO[w], "principalType": "ServicePrincipal", "roleDefinitionId": "/x/" + READER,
               "roleDefinitionName": "Key Vault Secrets User"} for i, (n, w) in enumerate((OLD | NOW).items())]
    for role, acts in {"owner": [], "ours": ["Microsoft.KeyVault/vaults/secrets/*"], "almost": ["Microsoft.KeyVault/vaults/secrets/readMetadata/action"]}.items():
        arm["/x/" + role] = {"properties": {"permissions": [{"actions": ["*"] if role == "owner" else [], "notActions": [], "dataActions": acts, "notDataActions": []}]}}
    rights.append({"id": "/sub/r/9", "scope": f"/subscriptions/{SUB}", "principalId": "00000000-0000-4000-8000-0000000000dd", "principalType": "User", "roleDefinitionId": "/x/owner", "roleDefinitionName": "Owner"})
    return {"arm": arm, "rights": rights, "writes": [], "deleted": {}, "open": False, "lose": 0, "ignore": False, "late": 0, "before": [], "vid": VID, "other": None, "others": [], "kept": 90,
            "runs_as": {"job-v501-prod-render": "id-v501-prod-render", "job-v501-prod-settlement": "id-v501-prod-settlement", "job-r184-lane-long": "id-vr-prod-lane-long"}}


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

    def stops(self, **over):
        said = {"check": "keys-stops", "pass": True, "run": "job-1", "asOf": iso(0), "admissionStopped": True, "dispatchStopped": True, "planOpen": False, **over}
        (self.at / "stops.txt").write_text("R55CHECK " + json.dumps(said) + "\n")
        return ["-Stops", str(self.at / "stops.txt")]

    def dry(self, st, step, *more):
        """A dry run with the receipts that it needs."""
        if not more:
            more = [x for n, s in (("-RightsReceipt", "rights"), ("-OffReceipt", "off")) if (s, step) in (("rights", "off"), ("rights", "delete"), ("off", "delete"))
                    for x in (n, self.file(s, "receipt")[1])]
        return self(st, step, *more)

    def apply(self, st, step, plan=None, back=False):
        if plan is None:
            code, same, said = self.dry(st, step, *(["-Undo", "-Receipt", self.file(step, "receipt")[1]] if back else []))
            assert code == 0 and same["writes"] == [] and "nothing was changed" in said, said
            plan = self.file(step, "undo-plan" if back else "plan")
        return self(st, step, *(["-Undo"] if back else []), "-Apply", *self.stops(), *plan)

    def day_later(self, st, step="off"):
        """A full day after the switching off: its receipt is a day old, and every job has worked since."""
        path = Path(self.file(step, "receipt")[1])
        doc = json.loads(path.read_text())
        path.write_text(json.dumps({**doc, "endedAt": iso(-30)}))
        return {**st, "open": True}


@pytest.fixture
def run(tmp_path):
    return Shell(tmp_path)


def secret(st, n):
    return st["arm"][f"{VID}/secrets/{n}"]


def test_the_three_steps_in_order_and_each_way_back(run):
    first = state()
    assert run(first, "off")[0] != 0 and run(first, "delete")[0] != 0                     # the order holds: no receipt, no next step
    code, st, said = run.apply(first, "rights")
    assert code == 0, said
    assert [w[0] for w in st["writes"]] == ["right-"] * 4 and {r["scope"].split("/")[-1] for r in st["rights"]} == {*NOW, SUB}
    receipt = json.loads(Path(run.file("rights", "receipt")[1]).read_text())
    assert receipt["result"] == "PASS" and len(receipt["stops"]) == 4
    notes = sorted(run.at.glob("r258-rights-change-*.json"))
    assert [json.loads(n.read_text())["change"]["entry"] for n in notes] == list(OLD) and all(n.stat().st_mode & 0o222 == 0 for n in notes)
    code, back, said = run.apply(st, "rights", back=True)
    assert code == 0 and sorted((r["scope"], r["principalId"]) for r in back["rights"]) == sorted((r["scope"], r["principalId"]) for r in first["rights"]), said
    assert run.dry(first, "off")[0] != 0                                           # still readable
    code, st, said = run.apply(st, "off")
    assert code == 0 and [secret(st, n)["properties"]["attributes"]["enabled"] for n in (*OLD, *NOW)] == [False] * 4 + [True] * 4, said
    code, back, said = run.apply(st, "off", back=True)
    assert code == 0 and all(secret(back, n)["properties"]["attributes"]["enabled"] for n in OLD), said
    st = run.day_later(st)
    code, same, _ = run.dry({**st, "open": False}, "delete")
    assert code != 0 and same["writes"] == [] and not same["deleted"]               # the vault cannot be reached from here
    code, gone, said = run.apply(st, "delete")
    assert code == 0 and sorted(gone["deleted"]) == sorted(OLD) and all(f"{VID}/secrets/{n}" in gone["arm"] for n in NOW), said
    assert "older version that is still on" in run.dry(st, "delete")[2]
    done = json.loads(Path(run.file("delete", "receipt")[1]).read_text())
    assert all(t["recoverableUntil"] and len(t["versions"]) == 2 for t in done["todo"]) and set(done["before"]) == {"rights", "off"}
    code, back, said = run.apply(gone, "delete", back=True)
    assert code == 0 and not back["deleted"] and all(f"{VID}/secrets/{n}" in back["arm"] for n in OLD), said


@pytest.mark.parametrize("other, writes, word", [((1, "right"), 1, "something else changed"), ((2, "program"), 2, "something else changed"), ((1, "teams-fal-happy-render"), 1, "not switched on"),
                                                 ((3, "fal-render"), 3, "something else changed"), ((4, "fal-adopter-read"), 4, "not switched on")])
def test_everything_is_looked_at_again_before_each_change_and_at_the_end(run, other, writes, word):
    code, st, said = run.apply({**state(), "other": None}, "rights")
    assert code == 0, said
    assert run(state(), "rights")[0] == 0
    code, st, said = run.apply({**state(), "other": other}, "rights", run.file("rights", "plan"))
    assert code != 0 and len(st["writes"]) == writes and word in said, said
    receipt = run.file("rights", "receipt")[1]
    assert json.loads(Path(receipt).read_text())["result"] == "NOT COMPLETE"
    code, _, said = run.dry(st | {"other": None}, "off", "-RightsReceipt", receipt)
    assert code != 0 and "does not count" in said


@pytest.mark.parametrize("over", [{"dispatchStopped": False}, {"admissionStopped": False}, {"planOpen": True}, {"pass": False}, {"asOf": iso(-1)}, {"asOf": iso(1)}, {"check": "keys-recorded"}, {"run": ""}])
def test_only_the_ledgers_own_fresh_word_lets_a_change_begin(run, over):
    assert run(state(), "rights")[0] == 0
    code, st, _ = run(state(), "rights", "-Apply", *run.file("rights", "plan"), *run.stops(**over))
    assert code != 0 and st["writes"] == []


def test_deleting_needs_work_done_after_the_switching_off_and_a_real_way_back(run):
    st = run.apply(run.apply(state(), "rights")[1], "off")[1]
    code, same, said = run.dry({**st, "open": True}, "delete")
    assert code != 0 and "less than a full day" in said                            # the receipt is of today, whatever Azure's date says
    st = run.day_later(st)
    idle = copy.deepcopy(st)
    idle["arm"][f"{RG}/Microsoft.App/jobs/job-r184-adopter/executions"]["value"][0]["properties"]["startTime"] = iso(-40)
    code, _, said = run.dry(idle, "delete")
    assert code != 0 and "job-r184-adopter has not ended a run since" in said
    code, gone, said = run.apply({**st, "kept": 0}, "delete")
    assert code != 0 and len(gone["writes"]) == 1 and "does not match" in said     # deleted without a way back: stop at the first
    code, gone, said = run.apply({**st, "lose": 2}, "delete")
    assert code != 0 and len(gone["writes"]) == 2


def test_a_plan_back_is_made_from_todays_facts(run):
    st = run.apply(state(), "rights")[1]
    plan = run.file("rights", "plan")
    assert run(st, "rights", "-Undo", "-Apply", *run.stops(), *plan)[0] != 0       # a plan forward is no plan back
    changed = copy.deepcopy(st)
    _reader(changed, scope=f"{VID}/secrets/fal-render", id="/again", principalId=WHO["id-v501-prod-render"])
    code, same, said = run.dry(changed, "rights", "-Undo", "-Receipt", run.file("rights", "receipt")[1])
    assert code != 0 and "has a reader again" in said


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
    (lambda s: s["rights"][0].update(condition="@Resource[x] StringEquals 'y'"), "readers are not exactly"),
    (lambda s: _reader(s, scope=VID, roleDefinitionId="/x/ours", condition="@x"), "wider scope"),
    (lambda s: s["others"].append({"id": "/x/vm", "name": "vm-old", "type": "Microsoft.Compute/virtualMachines", "identity": {"userAssignedIdentities": {"/x/id-v501-prod-render": {}}}}), "runs as an old reader"),
    (lambda s: s["others"].append({"id": "/x/job", "name": "elsewhere", "type": "Microsoft.App/jobs", "identity": {"userAssignedIdentities": {"/x/id-v501-prod-render": {}}}}), "was not looked at"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-r184-lane-long/executions"]["value"].append({"properties": {"status": "Running"}}), "does not show its settings"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-r184-lane-long/executions"]["value"].append({"properties": {"status": "Running", "template": {"containers": [{"env": [{"name": "X", "value": "team-fal-render"}]}]}}}), "still names"),
    (lambda s: s["arm"][VID]["properties"].pop("softDeleteRetentionInDays"), "how long"),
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
    assert code != 0 and same["writes"] == [] and "from the reviewed plan" in said


@pytest.mark.parametrize("lose", [1, 3])
def test_a_lost_answer_stops_with_a_receipt_that_says_so_and_nothing_is_repeated(run, lose):
    code, st, _ = run.apply({**state(), "lose": lose}, "rights")
    assert code != 0 and len(st["writes"]) == lose
    path = run.file("rights", "receipt")
    states = [t["state"] for t in json.loads(Path(path[1]).read_text())["todo"]]
    assert states == ["done"] * (lose - 1) + ["sent, end not known"] + ["planned"] * (4 - lose)
    code, same, _ = run.dry({**st, "lose": 0}, "rights", "-Undo", "-Receipt", path[1])
    assert code != 0 and same["writes"] == []                                     # an unclear end is for a person, not for this program


def test_a_change_that_azure_did_not_make_is_never_called_done(run):
    code, st, said = run.apply({**state(), "ignore": True}, "rights")
    assert code != 0 and len(st["writes"]) == 1 and "does not match" in said


def test_only_an_approved_file_and_the_ledgers_word_start_a_change(run):
    st = state()
    assert run(st, "rights")[0] == 0
    plan = run.file("rights", "plan")
    stops = run.stops()
    for flags in (["-Apply", *stops], ["-Apply", *plan], ["-Apply", *stops, *plan[:3], "0" * 64], ["-Undo", *plan], ["-Apply", "-Undo", *stops, *plan], plan, ["-Undo"]):
        code, same, _ = run(copy.deepcopy(st), "rights", *flags)
        assert code != 0 and same["writes"] == [], flags
    code, same, _ = run(st, "off", "-Apply", *stops, *plan)
    assert code != 0 and same["writes"] == []


def test_the_script_names_four_entries_to_change_and_never_reads_a_value():
    text = SCRIPT.read_text()
    assert set(re.findall(r"'([a-z-]+)' = 'id-", re.search(r"\$Old = .*", text)[0])) == set(OLD)
    code = text.split("#>", 1)[1]
    assert not re.search(r"secret'?, 'show|secret show|secret download|--value|network-rule|purge|az login", code)
    assert "kv-v43" not in code
