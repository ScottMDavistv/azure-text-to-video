"""R258: old_entries.ps1, really run in PowerShell against a stand-in for ``az``. It is never run against Azure by a test."""
import copy
import io
import json
import os
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "r55" / "keys" / "old_entries.ps1"
# Each kind that is asked itself: the version, and a whole answer without an identity, shaped after Microsoft's own documents of that kind (its "Get" page
# under learn.microsoft.com/rest/api, and github.com/Azure/bicep-types-az), read on January 1, 2027. Written here by hand, not taken from the script.
ANSWERS = {
    "Microsoft.App/containerApps": ("2026-01-01", {"properties": {"provisioningState": "Succeeded", "managedEnvironmentId": "/e", "latestRevisionName": "a--1", "configuration": {"ingress": None}, "template": {"containers": [{"image": "r/a:1", "name": "a"}]}}}),
    "Microsoft.App/jobs": ("2026-01-01", {"properties": {"provisioningState": "Succeeded", "environmentId": "/e", "configuration": {"triggerType": "Manual", "replicaTimeout": 10}, "template": {"containers": [{"image": "r/a:1", "name": "a"}]}}}),
    "Microsoft.App/managedEnvironments": ("2026-01-01", {"properties": {"provisioningState": "Succeeded", "deploymentErrors": None, "defaultDomain": "demo1.k4apps.io", "staticIp": "20.42.33.145", "zoneRedundant": True}}),
    "Microsoft.CognitiveServices/accounts": ("2026-05-01", {"kind": "SpeechServices", "sku": {"name": "S0"}, "etag": "e", "properties": {"provisioningState": "Succeeded", "endpoint": "https://a.cognitiveservices.azure.com/", "internalId": "i"}}),
    "Microsoft.ContainerRegistry/registries": ("2025-11-01", {"sku": {"name": "Standard", "tier": "Standard"}, "properties": {"provisioningState": "Succeeded", "loginServer": "a.azurecr.io", "creationDate": "2017-03-01T23:15:37Z", "adminUserEnabled": False}}),
    "Microsoft.Insights/metricAlerts": ("2026-01-01", {"location": "global", "properties": {"severity": 3, "enabled": True, "scopes": ["/r"], "evaluationFrequency": "PT1M", "windowSize": "PT15M", "criteria": {"allOf": []}}}),
    "Microsoft.Insights/scheduledQueryRules": ("2026-03-01", {"kind": "LogAlert", "properties": {"severity": 4, "enabled": False, "scopes": ["/r"], "evaluationFrequency": "PT5M", "criteria": {"allOf": []}}}),
    "Microsoft.OperationalInsights/workspaces": ("2026-03-01", {"properties": {"provisioningState": "Succeeded", "customerId": "c", "sku": {"name": "PerGB2018"}, "retentionInDays": 30}}),
    "Microsoft.Storage/storageAccounts": ("2026-06-01", {"kind": "Storage", "sku": {"name": "Standard_GRS", "tier": "Standard"}, "properties": {"provisioningState": "Succeeded", "creationTime": "2017-06-01T02:42:41Z", "primaryLocation": "eastus2",
                                          "primaryEndpoints": {"blob": "https://a.blob.core.windows.net/"}, "statusOfPrimary": "available", "supportsHttpsTrafficOnly": False}}),
    "Microsoft.KeyVault/vaults": ("2026-10-01-preview", {"properties": {"tenantId": "t", "sku": {"family": "A", "name": "standard"}, "vaultUri": "https://a.vault.azure.net", "provisioningState": "Succeeded", "accessPolicies": []}}),
    "Microsoft.Insights/actionGroups": ("2024-10-01-preview", {"location": "Global", "properties": {"groupShortName": "a", "enabled": False, "emailReceivers": []}}),
}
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
import json
path, a = STATE, sys.argv[1:]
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
    done(st["others"] + [{"id": k, "name": k.split("/")[-1], "type": "Microsoft.App/jobs", "identity": {"type": "UserAssigned", "userAssignedIdentities": {st["ids"] + st["runs_as"][k.split("/")[-1]]: {}}}}
                         for k in st["arm"] if k.split("/")[-1] in st["runs_as"]])
if a[:2] == ["resource", "list"]: done([{"id": k, "name": k.split("/")[-1]} for k in st["arm"] if ("/" + arg("--resource-type") + "/").lower() in k.lower() and not k.endswith(("/executions", "/revisions")) and "/executions/" not in k])
if a[:3] == ["role", "assignment", "list"]:
    s = arg("--scope")
    if st["late"] and st["writes"] and "--include-inherited" not in a:
        st["late"] -= 1; done(st["before"])
    done([r for r in st["rights"] if r["scope"] == s or ("--include-inherited" in a and s.startswith(r["scope"] + "/"))])
if a[:3] == ["role", "assignment", "delete"]:
    st["before"] = [r for r in st["rights"] if r["id"] == arg("--ids")]
    if not st["ignore"]: st["rights"] = [r for r in st["rights"] if r["id"] != arg("--ids")]
    done(write=["right-", arg("--ids").split("/")[-1]])
if a[0] == "rest" and arg("--method") == "put":
    at = arg("--url").replace("https://management.azure.com", "").partition("?")[0]
    had, scope = json.load(open(arg("--body")[1:], encoding="utf-8"))["properties"], at.partition("/r/")[0]
    st["rights"].append({"condition": None, "conditionVersion": None, "delegatedManagedIdentityResourceId": None, "description": None, **had, "id": at, "name": at.split("/")[-1], "scope": scope, "type": "T",
                         "roleDefinitionName": "Key Vault Secrets User", "createdBy": "now", "createdOn": "now", "updatedBy": "now", "updatedOn": "now", **st["odd_right"]})
    done({}, write=["right+", scope.split("/")[-1]])
if a[:4] == ["containerapp", "job", "logs", "show"]:
    if st["own_log"] is not True: sys.exit("no log yet")
    print("\\n".join("2027-01-01T00:00:00Z " + l for l in st["logs"][arg("--execution")])); done()
if a[:2] == ["keyvault", "secret"]:
    if not st["open"]: sys.exit("no network")
    pre = st["vid"] + "/secrets/"
    if a[2] == "list": done([k[len(pre):] for k in st["arm"] if k.startswith(pre)])
    if a[2] == "list-deleted":
        import datetime
        day = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=st["kept"])).isoformat()
        done([[n, "https://x/deletedsecrets/" + n if st["kept"] else None, day] for n in sorted(st["deleted"])] if "," in arg("--query") else sorted(st["deleted"]))
    n = arg("--name")
    if a[2] == "list-versions": done([["https://x/secrets/" + n + "/" + v, on] for v, on in (("b" * 32, st["older_on"]), ("a" * 32, st["arm"][pre + n]["properties"]["attributes"]["enabled"]))])
    if a[2] == "delete": st["deleted"][n] = st["arm"].pop(pre + n); done("x", write=["delete", n])
    if a[2] == "recover": st["arm"][pre + n] = st["deleted"].pop(n); done("x", write=["recover", n])
if a[0] == "rest" and arg("--method") == "post" and arg("--url").endswith("/start?api-version=2024-03-01"):
    job = arg("--url").replace("https://management.azure.com", "").partition("/start?")[0]
    body = json.load(open(arg("--body")[1:], encoding="utf-8"))
    c = body["containers"][0]
    assert c["command"][:2] == ["python", "-c"] and "args" not in c
    st["asked"].append([job.split("/")[-1], *c["command"][3:]])
    run = job.split("/")[-1] + "-x" + str(len(st["asked"]))
    say = {**st["ledger"][c["command"][3]].get(c["command"][4] if len(c["command"]) > 4 else "", {}), "run": run}
    for n, over in st["ledger_over"]:
        if n == len(st["asked"]): say.update(over)
    if say.pop("other_image", None): c["image"] = "another"
    if say.pop("other_size", None): c["resources"] = {"cpu": 4}
    if say.pop("other_setting", None): c["env"] = c["env"] + [{"name": "X", "value": "1"}]
    if say.pop("late_run", None): st["arm"][st["vid"].partition("/Microsoft.KeyVault")[0] + "/Microsoft.App/jobs/job-v501-prod-render/executions"]["value"].append({"name": "late", "properties": {"status": "Succeeded"}})
    if say.pop("late_right", None): st["rights"].append({**st["rights"][0], "id": "/later"})
    if (late := say.pop("late_change", None)): st["rights"][0].update(late)                       # the same right, under the same ID
    if say.pop("late_role", None): st["arm"]["/x/4633458b-17de-408a-b874-0445c86b69e6"]["properties"]["permissions"][0]["dataActions"].append("Microsoft.KeyVault/vaults/keys/read")
    if say.pop("late_role_gone", None): del st["arm"]["/x/4633458b-17de-408a-b874-0445c86b69e6"]
    st["arm"][job + "/executions/" + run] = {"name": run, "properties": {"status": "Succeeded", "template": body}}
    if not st.get("hides"): st["arm"][job + "/executions"]["value"].append({"name": run, "properties": {"status": "Succeeded"}})
    st["logs"][run] = ["starting", "R55CHECK " + json.dumps(say)] * 2
    done({"name": run})
if a[0] == "rest" and "api.loganalytics.io" in arg("--url"):
    run = json.load(open(arg("--body")[1:], encoding="utf-8"))["query"].split("startswith '")[1].split("-'")[0]
    done({"tables": [{"columns": [{"name": "t"}, {"name": "l"}], "rows": [["x", l] for l in st["logs"][run]]}]})
if a[0] == "rest" and arg("--method") == "post":                    # what runs as this identity, as Azure lists it
    at = arg("--url")
    if at.startswith("@"): at, first = open(at[1:], encoding="utf-8").read(), False
    else:
        first = True
        assert json.load(open(arg("--uri-parameters")[1:], encoding="utf-8")) == {"api-version": "2021-09-30-preview"}
    me = at.replace("https://management.azure.com", "").partition("?")[0]
    assert me.endswith("/listAssociatedResources"), me
    me = me.rpartition("/")[0].lower()
    if me in map(str.lower, st["holders_refused"]): sys.exit("403")
    mine = [{"id": k, "type": "microsoft.app/jobs"} for k in st["arm"] if (st["ids"] + st["runs_as"].get(k.split("/")[-1], "?")).lower() == me]
    mine += [{"id": o["id"], "type": o["type"]} for o in st["others"] if me in [x.lower() for x in ((o.get("identity") or {}).get("userAssignedIdentities") or {})]]
    mine += [x for who, x in st["more_holders"] if (st["ids"] + who).lower() == me]
    mine = [x for x in mine if x["id"].split("/")[-1] not in st["unlisted"]]
    pages = [mine[:1], mine[1:]] if len(mine) > 1 else [mine]
    done({"totalCount": len(mine) + st["miscount"], "value": pages[0 if first else 1], **({"nextLink": at.partition("?")[0] + "?skiptoken=x&y=1"} if first and len(pages) > 1 else {})}
         if first or len(pages) > 1 else {})
if a[0] == "rest":
    at = arg("--url")
    if at.startswith("@"): at = open(at[1:], encoding="utf-8").read()                 # the next page
    elif "--uri-parameters" in a:
        q = json.load(open(arg("--uri-parameters")[1:], encoding="utf-8"))
        assert q == ({"api-version": "2020-10-01", "$filter": "atScope()"} if "roleEligibility" in at else {"api-version": "2022-10-01"}), q
    url = at.replace("https://management.azure.com", "").partition("?")[0]
    it = next((o for o in st["others"] if o["id"] == url), None)
    if it and (url.startswith("/x/") or "preview" in at): assert at.endswith("=" + st["answers"][it["type"]][0]), at      # asked itself, in exactly its version
    if it and it["type"] in st["answers"] and not it.get("refuses") and arg("--method") == "get":
        doc, own = {"id": url, "type": it["type"], "name": url.split("/")[-1], "location": "eastus2", "tags": {}, **st["answers"][it["type"]][1]}, st["arm"].get(url, {})
        doc = {**doc, **own, "properties": {**doc["properties"], **own.get("properties", {})}}
        for w in it.get("lacks", []): (doc["properties"] if w[0] == "." else doc).pop(w.lstrip("."))
        done({**doc, **it.get("instead", {})})
    if url not in st["arm"]: sys.exit(st["no_licence"] if "roleEligibility" in url else "404")
    if arg("--method") == "get": done(st["arm"][url])
    if arg("--method") == "patch":
        body = json.load(open(arg("--body")[1:], encoding="utf-8"))
        assert body == {"properties": {"attributes": {"enabled": body["properties"]["attributes"]["enabled"]}}}
        st["arm"][url]["properties"]["attributes"]["enabled"] = body["properties"]["attributes"]["enabled"]
        done({}, write=["enabled=" + str(body["properties"]["attributes"]["enabled"]), url.split("/")[-1]])
sys.exit("unexpected: " + repr(a))
'''


ELIGIBLE = "{}/providers/Microsoft.Authorization/roleEligibilityScheduleInstances".format
ELIGIBLE = lambda n, at=ELIGIBLE: at(f"{VID}/secrets/{n}")                                       # noqa: E731
DELEGATED = [f"/subscriptions/{SUB}{x}/providers/Microsoft.ManagedServices/registrationAssignments" for x in ("", "/resourceGroups/rg-video-render-prod-foundation")]
MORE = {"condition": None, "conditionVersion": None, "delegatedManagedIdentityResourceId": None, "description": None, "createdBy": "a", "createdOn": "b", "updatedBy": "c", "updatedOn": "d"}


def iso(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def program(kind, name, env, trigger="Schedule", runs=()):
    at = f"{RG}/Microsoft.App/{kind}/{name}"
    return {at: {"id": at, "properties": {"configuration": {"triggerType": trigger}, "template": {"containers": [{"name": "x", "image": "ours", "env": [{"name": k, "value": v} for k, v in env.items()]}]}}},
            **({at + "/executions": {"value": [{"properties": {"status": s, "startTime": iso(0)}, "name": f"{name}-{i}"} for i, s in enumerate(runs or ["Succeeded"])]}} if kind == "jobs" else {}),
            **({at + "/revisions": {"value": [{"properties": {"active": False, "template": {"containers": [{"env": [{"name": "X", "value": "fal-render"}]}]}}}]}} if kind == "containerApps" else {})}


JOB = {"billing": "job-r184-collector", "requests": "job-r184-collector", "clip": "job-r184-adopter", "render": "job-r184-lane-long"}
RUNS_AS = {"billing": "id-vr-prod-ledger-collector", "requests": "id-vr-prod-ledger-collector", "clip": "id-vr-prod-lv-adopter", "render": "id-vr-prod-lane-long"}
DID = {p: {"use": "e" * 32, "execution": j + "-abc1234", "job": f"{RG}/Microsoft.App/jobs/{j}", "identity": WHO[RUNS_AS[p]], "evidence": "ev:tick:d-1-g9", "keyIdFp": "f" * 64} for p, j in JOB.items()}


def ledger(worked=0):
    """What the three jobs say about the ledger."""
    stop = {"check": "keys-stops", "pass": True, "asOf": iso(0), "admissionStopped": True, "dispatchStopped": True, "stopVersion": 7, "planOpen": False, "idle": True, "keyFence": ""}
    use = lambda *ps: {"check": "keys-used", "pass": True, **{p: {"version": "a" * 32, "confirmed": True, "workedAt": iso(worked), **DID[p]} for p in ps}}      # noqa: E731
    return {"stops": {"": stop}, "used": {"billing": use("billing", "requests"), "clip": use("clip"), "render": use("render")}}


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
    runs_as = {"job-v501-prod-render": "id-v501-prod-render", "job-v501-prod-settlement": "id-v501-prod-settlement", "job-r184-lane-long": "id-vr-prod-lane-long"}
    for job, who in runs_as.items():
        arm[f"{RG}/Microsoft.App/jobs/{job}"]["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/{who}": {}}}
    rights = [{"id": f"{VID}/secrets/{n}/r/{i}", "scope": f"{VID}/secrets/{n}", "principalId": WHO[w], "principalType": "ServicePrincipal", "roleDefinitionId": "/x/" + READER,
               "roleDefinitionName": "Key Vault Secrets User", "name": str(i), "type": "T", **MORE} for i, (n, w) in enumerate((OLD | NOW).items())]
    for role, acts in {"owner": [], "ours": ["Microsoft.KeyVault/vaults/secrets/*"], "almost": ["Microsoft.KeyVault/vaults/secrets/readMetadata/action"]}.items():
        arm["/x/" + role] = {"properties": {"permissions": [{"actions": ["*"] if role == "owner" else [], "notActions": [], "dataActions": acts, "notDataActions": []}]}}
    arm["/x/" + READER] = {"properties": {"roleName": "Key Vault Secrets User", "permissions": [{"actions": [], "notActions": [], "dataActions": ["Microsoft.KeyVault/vaults/secrets/getSecret/action"], "notDataActions": []}]}}
    for n in (*OLD, *NOW):
        arm[ELIGIBLE(n)] = {"value": []}
    for at in DELEGATED:
        arm[at] = {"value": []}
    rights.append({"id": "/sub/r/9", "scope": f"/subscriptions/{SUB}", "principalId": "00000000-0000-4000-8000-0000000000dd", "principalType": "User", "roleDefinitionId": "/x/owner", "roleDefinitionName": "Owner", "name": "9", "type": "T", **MORE})
    return {"arm": arm, "rights": rights, "writes": [], "deleted": {}, "open": False, "lose": 0, "ignore": False, "late": 0, "before": [], "vid": VID, "older_on": False, "asked": [], "logs": {}, "ledger_over": [], "no_licence": "other", "odd_right": {}, "own_log": False, "holders_refused": [], "more_holders": [], "unlisted": [], "miscount": 0, "ids": f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/",
            "ledger": ledger(), "other": None, "others": [], "answers": ANSWERS, "kept": 90, "runs_as": runs_as}


PERSON = "00000000-0000-4000-8000-0000000000e1"
GO = ["-LogWorkspace", "00000000-0000-4000-8000-0000000000cc", "-NobodyElse"]


CLIENT = r"""#!/bin/bash
exec 3<>/dev/tcp/127.0.0.1/PORT
printf '%s\0' "$@" >&3; printf '\1' >&3
read -r code <&3; cat <&3; exit "$code"
"""


class Az(socketserver.StreamRequestHandler):
    """``az`` as a small shell script that asks this process: a new Python for each of some hundred questions would take minutes."""
    code = compile(AZ, "az", "exec")

    def handle(self):
        sent = b""
        while not sent.endswith(b"\1"):
            sent += self.connection.recv(65536)
        out, left = io.StringIO(), 1

        def leave(code=0):
            raise SystemExit(code)
        try:
            exec(self.code, {"STATE": self.server.state, "sys": SimpleNamespace(argv=["az", *sent[:-1].decode().split("\0")[:-1]], exit=leave), "print": lambda x: out.write(str(x) + "\n")})  # noqa: S102
        except SystemExit as end:
            left = end.code if type(end.code) is int else 1
        except Exception:                                    # the stand-in's own failed check is an error of az
            left = 1
        self.wfile.write(f"{left}\n{out.getvalue() if left == 0 else ''}".encode())


class Shell:
    def __init__(self, at):
        self.at = at
        shutil.copy(SCRIPT, at / SCRIPT.name), shutil.copy(SCRIPT.with_name("check.py"), at / "check.py")
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Az)
        self.server.daemon_threads, self.server.state = True, str(at / "state.json")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        (at / "az").write_text(CLIENT.replace("PORT", str(self.server.server_address[1])))
        (at / "az").chmod(0o755)

    def __call__(self, st, step, *flags):
        (self.at / "state.json").write_text(json.dumps({**st, "writes": [], "asked": [], "logs": {}}))
        got = subprocess.run([PWSH, "-NoLogo", "-NoProfile", "-File", str(self.at / SCRIPT.name), "-Step", step, *flags], capture_output=True, text=True, timeout=180, check=False, cwd=self.at,
                             env={**os.environ, "PATH": f"{self.at}{os.pathsep}{os.environ['PATH']}", "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "R258_TEST": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        return got.returncode, json.loads((self.at / "state.json").read_text()), got.stdout + got.stderr

    def file(self, step, kind):
        path = sorted(self.at.glob(f"r258-{step}-{kind}-*.json"))[-1]
        return ["-Plan", str(path), "-Sha256", sha256(path.read_bytes()).hexdigest()]

    def dry(self, st, step, *more):
        """A dry run with the receipts that it needs."""
        if not more:
            more = [x for n, s in (("-RightsReceipt", "rights"), ("-OffReceipt", "off")) if (s, step) in (("rights", "off"), ("rights", "delete"), ("off", "delete"))
                    for x in (n, self.file(s, "receipt")[1])]
        return self(st, step, *more)

    def apply(self, st, step, plan=None, back=False):
        if plan is None:
            code, same, said = self.dry(st, step, *(["-Undo", "-Receipt", self.file(step, "receipt")[1]] if back else []))
            assert code == 0 and same["writes"] == [] and "nothing was changed" in flat(said), said
            plan = self.file(step, "undo-plan" if back else "plan")
        return self(st, step, *(["-Undo"] if back else []), "-Apply", *GO, *plan)

    done = {}

    def after(self, step):
        """Right after this step, done well. Really run once for all tests; each test gets its own copy of the state and of the files."""
        if step not in self.done:
            first = Shell(Path(tempfile.mkdtemp()))
            code, st, said = first.apply(state() if step == "rights" else first.after("rights"), step)
            assert code == 0, said
            self.done[step] = (first.at, st)
        at, st = self.done[step]
        for f in at.glob("r258-*.json"):
            shutil.copy(f, self.at / f.name)
        return copy.deepcopy(st)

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
    assert receipt["result"] == "PASS" and len(receipt["stops"]) == 9 and st["asked"] == [["job-r184-collector", "stops"]] * 9     # before and after each, and at the end
    notes = sorted(run.at.glob("r258-rights-change-*.json"))
    assert [json.loads(n.read_text())["change"]["entry"] for n in notes] == list(OLD) and all(n.stat().st_mode & 0o222 == 0 for n in notes)
    code, back, said = run.apply(st, "rights", back=True)
    same = lambda s: sorted((r["id"], r["scope"], r["principalId"]) for r in s["rights"])                  # noqa: E731
    assert code == 0 and same(back) == same(first), said
    assert run.dry(first, "off")[0] != 0                                           # still readable
    code, st, said = run.apply(st, "off")
    assert code == 0 and [secret(st, n)["properties"]["attributes"]["enabled"] for n in (*OLD, *NOW)] == [False] * 4 + [True] * 4, said
    code, back, said = run.apply(st, "off", back=True)
    assert code == 0 and all(secret(back, n)["properties"]["attributes"]["enabled"] for n in OLD), said
    st = run.day_later(st)
    code, same, _ = run.dry({**st, "open": False}, "delete")
    assert code != 0 and same["writes"] == [] and not same["deleted"]               # the vault cannot be reached from here
    code, gone, said = run.apply(st, "delete")
    assert gone["asked"].count(["job-r184-lane-long", "used", "render"]) == 4 and len(gone["asked"]) == 4 * 5 + 1
    assert code == 0 and sorted(gone["deleted"]) == sorted(OLD) and all(f"{VID}/secrets/{n}" in gone["arm"] for n in NOW), said
    code, same, said = run.dry({**st, "older_on": True}, "delete")
    assert code != 0 and "older version that is still on" in flat(said)
    run.dry(st, "delete")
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
    assert code != 0 and len(st["writes"]) == writes and word in flat(said), said
    receipt = run.file("rights", "receipt")[1]
    assert json.loads(Path(receipt).read_text())["result"] == "NOT COMPLETE"
    code, _, said = run.dry(st | {"other": None}, "off", "-RightsReceipt", receipt)
    assert code != 0 and "does not count" in flat(said)


@pytest.mark.parametrize("over, n, writes", [
    ({"dispatchStopped": False}, 1, 0), ({"admissionStopped": False}, 1, 0), ({"planOpen": True}, 1, 0), ({"idle": False}, 1, 0), ({"keyFence": "retire"}, 1, 0), ({"pass": False}, 1, 0), ({"asOf": iso(-1)}, 1, 0),
    ({"check": "keys-used"}, 1, 0), ({"run": "another"}, 1, 0), ({"other_image": True}, 1, 0), ({"other_size": True}, 1, 0), ({"other_setting": True}, 1, 0), ({"asOf": iso(-11 / 60)}, 1, 0), ({"late_run": True}, 1, 0), ({"late_right": True}, 1, 0),
    ({"stopVersion": 8}, 2, 1), ({"planOpen": True}, 3, 1), ({"stopVersion": 8}, 6, 3), ({"stopVersion": 8}, 9, 4), ({"late_run": True}, 9, 4)])
def test_the_ledger_itself_is_asked_before_each_change_and_at_the_end(run, over, n, writes):
    assert run(state(), "rights")[0] == 0
    code, st, said = run({**state(), "ledger_over": [[n, over]]}, "rights", "-Apply", *GO, *run.file("rights", "plan"))
    assert code != 0 and len(st["writes"]) == writes, said
    if writes:
        assert json.loads(Path(run.file("rights", "receipt")[1]).read_text())["result"] == "NOT COMPLETE"


def test_deleting_needs_work_done_after_the_switching_off_and_a_real_way_back(run):
    st = run.after("off")
    code, same, said = run.dry({**st, "open": True}, "delete")
    assert code != 0 and "less than a full day" in flat(said)                            # the receipt is of today, whatever Azure's date says
    st = run.day_later(st)
    assert run.dry(st, "delete")[0] == 0
    plan = run.file("delete", "plan")
    for job, (who, word, over) in enumerate([("billing", "not really worked", {"workedAt": iso(-40)}), ("requests", "not really worked", {"workedAt": None}), ("clip", "not confirmed", {"confirmed": False}),
                                             ("render", "not confirmed", {"version": "c" * 32}), ("render", "not really worked", {"workedAt": iso(-31)})]):
        bad = copy.deepcopy(st)
        bad["ledger"]["used"]["billing" if who == "requests" else who][who].update(over)
        code, same, said = run.apply(bad, "delete", plan)
        assert code != 0 and same["writes"] == [] and f"{who} key" in flat(said) and word in flat(said), (job, said)
    code, gone, said = run.apply({**st, "kept": 0}, "delete")
    assert code != 0 and len(gone["writes"]) == 1 and "does not match" in flat(said)     # deleted without a way back: stop at the first
    code, gone, said = run.apply({**st, "lose": 2}, "delete")
    assert code != 0 and len(gone["writes"]) == 2


def test_a_plan_back_is_made_from_todays_facts(run):
    st = run.after("rights")
    plan = run.file("rights", "plan")
    assert run(st, "rights", "-Undo", "-Apply", *GO, *plan)[0] != 0       # a plan forward is no plan back
    changed = copy.deepcopy(st)
    _reader(changed, scope=f"{VID}/secrets/fal-render", id="/again", principalId=WHO["id-v501-prod-render"])
    code, same, said = run.dry(changed, "rights", "-Undo", "-Receipt", run.file("rights", "receipt")[1])
    assert code != 0 and "has a reader again" in flat(said)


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
    (lambda s: s["others"].append({"id": "/x/vm", "name": "vm-old", "type": "Microsoft.Compute/virtualMachines", "identity": {"type": "UserAssigned", "userAssignedIdentities": {f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/id-v501-prod-render": {}}}}), "runs as an old reader"),
    (lambda s: s["others"].append({"id": "/x/job", "name": "elsewhere", "type": "Microsoft.App/jobs", "identity": {"type": "UserAssigned", "userAssignedIdentities": {f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/id-v501-prod-render": {}}}}), "was not looked at"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-r184-lane-long/executions"]["value"].append({"properties": {"status": "Running"}}), "does not show its settings"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-r184-lane-long/executions"]["value"].append({"properties": {"status": "Running", "template": {"containers": [{"env": [{"name": "X", "value": "team-fal-render"}]}]}}}), "still names"),
    (lambda s: s["arm"][VID]["properties"].pop("softDeleteRetentionInDays"), "how long"),
    (lambda s: s["arm"][ELIGIBLE("fal-adopter-read")]["value"].append({"id": "/e/1", "properties": {"roleDefinitionId": "/x/" + READER, "principalId": "p", "principalType": "User", "scope": VID}}), "could still turn on"),
    (lambda s: s["arm"].pop(ELIGIBLE("team-fal-render")), "could not be read whole for team-fal-render"),
    (lambda s: s["arm"][ELIGIBLE("fal-render")].update(nextLink="https://x"), "could not be read whole for fal-render"),
    (lambda s: s["arm"][ELIGIBLE("fal-render")].update(nextLink="https://management.azure.com/gone"), "could not be read whole for fal-render"),
    (lambda s: (s["arm"][ELIGIBLE("fal-render")].update(nextLink="https://management.azure.com/two?x=1&y=%2F"), s["arm"].update({"/two": {"value": [{"id": "/e/2", "properties": {
        "roleDefinitionId": "/x/" + READER, "principalId": "p", "principalType": "User", "scope": VID}}]}})), "could still turn on"),
    (lambda s: s["arm"][DELEGATED[0]]["value"].append({"id": "x"}), "delegated to somebody outside"), (lambda s: s["arm"][DELEGATED[1]]["value"].append({"id": "x"}), "delegated to somebody outside"),
    (lambda s: s["arm"].pop(DELEGATED[1]), "could not be read whole whether access was delegated"),
    (lambda s: _reader(s, scope=f"{VID}/secrets/fal-adopter-read", roleDefinitionId="/x/ours"), "another reader than its own job"),
    (lambda s: _reader(s, scope=f"{VID}/secrets/fal-adopter-read", principalType="Group", principalId="g"), "another reader than its own job"),
    (lambda s: _reader(s, scope=f"{VID}/secrets/fal-adopter-read", principalType="User", principalId=PERSON), "a person"),
    (lambda s: _reader(s, scope=VID, principalType="User", principalId=PERSON, roleDefinitionId="/x/ours"), "a person"),
    (lambda s: next(r for r in s["rights"] if r["scope"].endswith("fal-adopter-read")).update(condition="@x"), "only under a condition"),
    (lambda s: s["rights"][0].update(news="x"), "does not know"), (lambda s: s["rights"][0].pop("conditionVersion"), "does not show its conditionVersion"),
    (lambda s: s["arm"]["/x/" + READER]["properties"]["permissions"][0].pop("notDataActions"), "could not be read whole"), (lambda s: s["arm"]["/x/owner"]["properties"].update(permissions=[]), "could not be read"),
    (lambda s: s["arm"].update({f"{RG}x/Microsoft.ManagedIdentity/userAssignedIdentities/id-v501-prod-render": {"properties": {"principalId": "00000000-0000-4000-8000-0000000000ee"}}}), "not exactly one identity"),
    (lambda s: _reader(s, scope=f"{VID}/secrets/teams-fal-happy-render"), "another reader than its own job"),
    (lambda s: s["rights"][0].update(delegatedManagedIdentityResourceId="/elsewhere"), "readers are not exactly"),
    (lambda s: _reader(s, principalId="00000000-0000-4000-8000-0000000000ff"), "readers are not exactly"),
    (lambda s: _reader(s, scope=VID, roleDefinitionId="/x/ours", roleDefinitionName="Our own role"), "wider scope"),
    (lambda s: _reader(s, scope=f"/subscriptions/{SUB}", roleDefinitionId="/x/ours", principalType="Group"), "wider scope"),
    (lambda s: _revision(s), "still names"),
    (lambda s: s["arm"][REVS].update(nextLink="https://x"), "not complete"),
    (lambda s: s["rights"][0].update(roleDefinitionId="/x/ours"), "readers are not exactly"),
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
    assert code != 0 and same["writes"] == [] and word in flat(said), said
    code, same, _ = run.apply(st, "rights", plan)
    assert code != 0 and same["writes"] == []


def test_a_small_difference_from_the_reviewed_plan_stops_it(run):
    st = state()
    assert run(st, "rights")[0] == 0
    plan = run.file("rights", "plan")
    secret(st, "team-fal-billing-read")["properties"]["secretUriWithVersion"] = "https://x/" + "b" * 32
    code, same, said = run.apply(st, "rights", plan)
    assert code != 0 and same["writes"] == [] and "from the reviewed plan" in flat(said)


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
    assert code != 0 and len(st["writes"]) == 1 and "does not match" in flat(said)


def test_only_an_approved_file_and_the_ledgers_word_start_a_change(run):
    st = state()
    assert run(st, "rights")[0] == 0
    plan = run.file("rights", "plan")
    stops = GO
    for flags in (["-Apply", *stops], ["-Apply", *plan], ["-Apply", *stops, *plan[:3], "0" * 64], ["-Undo", *plan], ["-Apply", "-Undo", *stops, *plan], ["-Apply", *stops[:2], *plan], ["-Apply", stops[2], *plan], plan, ["-Undo"]):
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


def test_a_refusal_for_lack_of_a_licence_is_no_proof_that_there_are_none(run):
    st = {**state(), "no_licence": "ERROR: (AadPremiumLicenseRequired) synthetic"}
    st["arm"].pop(ELIGIBLE("fal-render"))
    code, same, said = run(st, "rights")
    assert code != 0 and same["writes"] == [] and "no proof that there are none" in flat(said)


def test_a_person_who_can_read_counts_only_when_admin_names_exactly_him(run):
    st = state()
    _reader(st, scope=VID, principalType="User", principalId=PERSON, roleDefinitionId="/x/ours")
    assert run(st, "rights")[0] != 0 and run(st, "rights", "-PersonMayRead", "00000000-0000-4000-8000-0000000000e2")[0] != 0
    code, _, said = run(st, "rights", "-PersonMayRead", PERSON)
    assert code == 0 and "PERSON who can read values, named by ADMIN: " + PERSON in flat(said), said
    code, done, said = run.apply(st, "rights", run.file("rights", "plan"))
    assert code == 0 and json.loads(Path(run.file("rights", "receipt")[1]).read_text())["persons"] == [PERSON], said


def test_the_ledgers_word_may_be_nine_minutes_old_and_the_runs_own_log_is_read_first(run):
    assert run(state(), "rights")[0] == 0
    st = {**state(), "own_log": True, "ledger_over": [[1, {"asOf": iso(-9 / 60)}]]}
    code, done, said = run(st, "rights", "-Apply", *GO, *run.file("rights", "plan"))
    assert code == 0 and len(done["writes"]) == 4, said


def test_two_of_our_scripts_never_work_at_once(run):
    assert run(state(), "rights")[0] == 0
    other = subprocess.Popen([PWSH, "-NoProfile", "-Command", "$f = [System.IO.FileStream]::new('maintenance.lock', 'OpenOrCreate', 'ReadWrite', 'None'); 'held'; Start-Sleep 60"], cwd=run.at, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "held"
        code, same, said = run(state(), "rights", "-Apply", *GO, *run.file("rights", "plan"))
        assert code != 0 and same["writes"] == [] == same["asked"] and "another script of ours" in flat(said)
    finally:
        other.kill()
    assert run(state(), "rights", "-Apply", *GO, *run.file("rights", "plan"))[0] == 0


@pytest.mark.parametrize("fact", [*DID["clip"]])
def test_a_deletion_needs_all_facts_about_the_work_of_each_present_key(run, fact):
    st = run.day_later(run.after("off"))
    assert run.dry(st, "delete")[0] == 0
    plan = run.file("delete", "plan")
    for who, value in (("requests", ""), ("render", None), ("clip", "another"), ("render", DID["billing" if fact != "use" else "clip"][fact] if fact in ("execution", "job", "identity") else 7)):
        bad = copy.deepcopy(st)
        bad["ledger"]["used"]["billing" if who == "requests" else who][who].update({fact: value})
        if fact == "evidence" and value == "another":
            continue                                                                # its name is the ledger's own word
        code, same, said = run.apply(bad, "delete", plan)
        assert code != 0 and same["writes"] == [] and f"{who} key" in flat(said), (who, said)


def test_a_program_that_changed_since_step_one_needs_a_new_first_step(run):
    st = run.after("rights")
    _env(st, "job-r184-adopter", NEW="1")
    code, same, said = run.dry(st, "off")
    assert code != 0 and same["writes"] == [] and "begin again with step rights" in flat(said)


VM = {"id": "/x/vm", "name": "vm-old", "type": "Microsoft.Storage/storageAccounts"}                # a kind that can have an identity: asked itself
ML = "Microsoft.MachineLearningServices/workspaces"
AN_OLD_ONE = {"type": "UserAssigned", "userAssignedIdentities": {f"{RG}/Microsoft.ManagedIdentity/userAssignedIdentities/id-v501-prod-render": {}}}
LANE = {"id": "/x/else", "type": "Microsoft.App/jobs"}


@pytest.mark.parametrize("break_it, word", [
    (lambda s: (s["others"].append(VM), s["more_holders"].append(["id-v501-prod-render", {k: VM[k] for k in ("id", "type")}])), "runs as an old reader"),       # silent in the one list, named in the other
    (lambda s: (s["others"].append(VM), s["holders_refused"].append(s["ids"] + "id-v501-prod-render")), "so it is not known"),                              # silent, and it cannot be found out
    (lambda s: (s["others"].append({**VM, "identity": None}), s["holders_refused"].append(s["ids"] + "id-vr-prod-lane-long")), "so it is not known"),
    (lambda s: s["others"].append({**VM, "type": ML}), "may leave this kind out"),
    (lambda s: s["others"].append({**VM, "type": ML, "identity": {"type": "SystemAssigned"}}), "may leave this kind out"),                                  # what lies inside it does not show here
    (lambda s: s["others"].append({**VM, "type": "microsoft.servicefabric/clusters", "identity": {"type": "UserAssigned", "userAssignedIdentities": {"/another": {}}}}), "may leave this kind out"),
    (lambda s: s["others"].append({**VM, "identity": {"type": "UserAssigned", "userAssignedIdentities": {}}}), "does not show its identity whole"),
    (lambda s: s["others"].append({**VM, "identity": {"type": "SystemAssigned, UserAssigned", "userAssignedIdentities": {}}}), "does not show its identity whole"),
    (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-v501-prod-render"]["identity"].update(userAssignedIdentities={}), "does not show its identity whole"),
    (lambda s: s["others"].append({**VM, "type": "Microsoft.MadeUp/things"}), "this kind is not on the script's list"),
    (lambda s: s["others"].append({**VM, "type": "Microsoft.Storage/storageAccounts/inside"}), "this kind is not on the script's list"),                     # exactly the kind, not its beginning
    (lambda s: (s["others"].append({**VM, "type": "Microsoft.KeyVault/vaults"}), s["arm"].update({"/x/vm": {"identity": AN_OLD_ONE}})), "runs as an old reader"),
    (lambda s: (s["others"].append({**VM, "type": "Microsoft.Insights/actionGroups"}), s["arm"].update({"/x/vm": {"identity": {"type": "UserAssigned", "userAssignedIdentities": {}}}})), "does not show its identity whole"),
    (lambda s: (s["others"].append(VM), s["arm"].update({"/x/vm": {"identity": AN_OLD_ONE}})), "runs as an old reader"),                                   # silent in every list; only the resource itself says it
    (lambda s: (s["others"].append(VM), s["arm"].update({"/x/vm": {"identity": {"type": "UserAssigned"}}})), "does not show its identity whole"),
    (lambda s: s["others"].append({**VM, "refuses": True}), "failed"),                                                                                     # a known kind that cannot be asked itself
    (lambda s: (s["others"].append(VM), s["arm"].update({"/x/vm": {"id": "/x/another"}})), "is not about exactly this resource"),
    (lambda s: (s["others"].append(VM), s["arm"].update({"/x/vm": {"type": "Microsoft.Storage/other"}})), "is not about exactly this resource"),
    (lambda s: (s["others"].append(VM), s["arm"].update({"/x/vm": {"id": None}})), "is not about exactly this resource"),
    (lambda s: s["others"].append({**VM, "type": "Microsoft.KeyVault/vaults", "refuses": True}), "failed"),                                                                  # it cannot be asked itself
    (lambda s: s["others"].append({**VM, "identity": {"type": "SystemAssigned, UserAssigned"}}), "does not show its identity whole"),
    (lambda s: s["others"].append({**VM, "identity": {"userAssignedIdentities": None}}), "does not show its identity whole"),
    (lambda s: s["others"].append({**VM, "identity": {"type": "Whatever"}}), "does not show its identity whole"),                                            # none of Azure's four words
    (lambda s: s["others"].append({**VM, "identity": {"type": "SystemAssigned", "userAssignedIdentities": ["/an/old/one"]}}), "does not show its identity whole"),
    (lambda s: s.update(miscount=1), "is not whole"), (lambda s: s["more_holders"].append(["id-v501-prod-render", LANE]), "was not looked at"),
    (lambda s: s["unlisted"].append("job-r184-lane-long"), "two lists do not agree"),
    (lambda s: (s["runs_as"].pop("job-v501-prod-render")), "another identity than")])
def test_a_resource_whose_identity_is_not_known_stops_every_change(run, break_it, word):
    assert run(state(), "rights")[0] == 0
    plan, st = run.file("rights", "plan"), state()
    break_it(st)
    code, same, said = run(st, "rights")
    assert code != 0 and same["writes"] == [] and word in flat(said), said
    code, same, said = run.apply(st, "rights", plan)
    assert code != 0 and same["writes"] == [] and word in flat(said), said


def test_resources_without_an_identity_stand_in_the_plan_and_a_new_one_stops_it(run):
    st = {**state(), "others": [VM, {"id": VID + "/secrets/x", "type": "Microsoft.KeyVault/vaults/secrets"}, {"id": "/x/own", "name": "own", "type": "T/t", "identity": {"type": "SystemAssigned"}},
                              {"id": VID, "type": "Microsoft.KeyVault/vaults"}, {"id": "/x/other-vault/secrets/y", "type": "Microsoft.KeyVault/vaults/secrets"},
                              {"id": "/x/none", "type": "T/t", "identity": {"type": "None"}}]}
    code, _, said = run(st, "rights")
    assert code == 0 and "shows no identity: vm, a Microsoft.Storage/storageAccounts" in flat(said) and f"shows no identity: {VAULT}, a Microsoft.KeyVault/vaults" in flat(said).lower().replace("microsoft.keyvault", "Microsoft.KeyVault"), said
    plan = run.file("rights", "plan")
    assert json.loads(Path(plan[1]).read_text())["facts"]["withoutIdentity"] == sorted([{"id": "/x/vm", "kind": VM["type"]}, {"id": VID.lower(), "kind": "Microsoft.KeyVault/vaults"},
                                                                                                      {"id": "/x/other-vault/secrets/y", "kind": "Microsoft.KeyVault/vaults/secrets"}], key=lambda x: x["id"])
    code, same, said = run.apply({**st, "others": [*st["others"], {**VM, "id": "/x/new"}]}, "rights", plan)
    assert code != 0 and same["writes"] == [] and "from the reviewed plan" in flat(said)
    assert run.apply(st, "rights", plan)[0] == 0


@pytest.mark.parametrize("over", [{"late_change": c} for c in ({"description": "x"}, {"condition": "@x", "conditionVersion": "2.0"}, {"principalType": "Group"}, {"principalId": "00000000-0000-4000-8000-0000000000ee"},
                                                               {"roleDefinitionId": "/x/almost"}, {"delegatedManagedIdentityResourceId": "/x"}, {"news": "x"})] + [{"late_role": True}, {"late_role_gone": True}])
def test_the_same_right_with_other_words_or_another_meaning_stops_right_before_the_change(run, over):
    """The ID stays. The change comes after the long look, together with the ledger's word."""
    assert run(state(), "rights")[0] == 0
    code, same, said = run({**state(), "ledger_over": [[1, over]]}, "rights", "-Apply", *GO, *run.file("rights", "plan"))
    assert code != 0 and same["writes"] == [] and len(same["asked"]) == 1, said


@pytest.mark.parametrize("when", ["before the plan", "right before the change"])
def test_a_right_is_not_given_back_when_its_role_means_something_else_by_now(run, when):
    st = run.after("rights")
    back = ["-Undo", "-Receipt", run.file("rights", "receipt")[1]]
    if when == "before the plan":
        st["arm"]["/x/" + READER]["properties"]["permissions"][0]["dataActions"].append("Microsoft.KeyVault/vaults/keys/read")
        code, same, said = run.dry(st, "rights", *back)
    else:
        assert run.dry(st, "rights", *back)[0] == 0
        code, same, said = run({**st, "ledger_over": [[1, {"late_role": True}]]}, "rights", "-Undo", "-Apply", *GO, *run.file("rights", "undo-plan"))
    assert code != 0 and same["writes"] == [] and "means something else than when the right was taken" in flat(said), said


@pytest.mark.parametrize("change", [{"id": "/another"}, {"description": "x"}, {"conditionVersion": "2.0"}, {"condition": "@x"}, {"principalType": "Group"}, {"delegatedManagedIdentityResourceId": "/x"}, {"type": "U"}, {"news": "x"}])
def test_the_right_comes_back_with_every_attribute_or_it_is_not_called_good(run, change):
    st = run.after("rights")
    code, back, said = run.apply({**st, "odd_right": change}, "rights", back=True)
    assert code != 0 and len(back["writes"]) == 1, said


def test_a_run_of_an_old_job_or_a_changed_role_stops_the_next_change(run):
    for change in (lambda s: s["arm"][f"{RG}/Microsoft.App/jobs/job-v501-prod-render/executions"]["value"].append({"name": "late", "properties": {"status": "Succeeded"}}),
                   lambda s: s["arm"]["/x/" + READER]["properties"]["permissions"][0]["dataActions"].append("Microsoft.KeyVault/vaults/keys/read")):
        assert run(state(), "rights")[0] == 0
        st = state()
        change(st)
        code, same, said = run.apply(st, "rights", run.file("rights", "plan"))
        assert code != 0 and same["writes"] == [] and "from the reviewed plan" in flat(said)


def flat(said):
    """PowerShell breaks a long message where its window ends, with colors and a bar at each new line."""
    return " ".join(re.sub(r"\n\s*\|", " ", re.sub(r"\x1b\[[0-9;]*m", "", said)).split())


def test_a_list_of_runs_that_hides_our_own_run_proves_nothing_and_stops(run):
    assert run(state(), "rights")[0] == 0
    code, same, said = run.apply({**state(), "hides": True}, "rights", run.file("rights", "plan"))
    assert code != 0 and same["writes"] == [] and "does not show the run that was just started" in flat(said)


def test_a_receipt_about_other_entries_or_another_first_step_does_not_count(run):
    st = run.after("off")
    rights, off = (Path(run.file(s, "receipt")[1]) for s in ("rights", "off"))
    day = run.day_later(st)
    good = off.read_text()
    for change in (lambda d: d["todo"][0].update(entry="fal-requests-read"), lambda d: d["before"].update(rights="0" * 64), lambda d: d.update(result="NOT COMPLETE")):
        doc = json.loads(good)
        change(doc)
        off.write_text(json.dumps(doc))
        assert run(day, "delete", "-RightsReceipt", str(rights), "-OffReceipt", str(off))[0] != 0
    off.write_text(good)
    assert run(day, "delete", "-RightsReceipt", str(rights), "-OffReceipt", str(off))[0] == 0


def test_the_way_back_gives_the_whole_right_or_says_so(run):
    st = run.after("rights")
    code, back, said = run.apply({**st, "odd_right": {"condition": "@x"}}, "rights", back=True)
    assert code != 0 and len(back["writes"]) == 1, said
    assert json.loads(Path(run.file("rights", "undo-receipt")[1]).read_text())["result"] == "NOT COMPLETE"


def test_every_version_comes_back_or_the_way_back_is_not_called_good(run):
    st = run.day_later(run.after("off"))
    code, gone, said = run.apply(st, "delete")
    assert code == 0, said
    code, back, said = run.apply({**gone, "older_on": True}, "delete", back=True)
    assert code != 0 and len(back["writes"]) == 1 and "does not match" in flat(said)


def test_every_resource_that_stops_it_is_named_with_its_kind(run):
    st = {**state(), "others": [{**VM, "id": "/x/one", "type": "Microsoft.MadeUp/things"}, {**VM, "id": "/x/two", "type": "Microsoft.Other/kind"}, {**VM, "id": "/x/three", "type": ML}]}
    code, same, said = run(st, "rights")
    assert code != 0 and same["writes"] == [] and "3 resource(s) run" in flat(said), said
    for word in ("one, a Microsoft.MadeUp/things", "two, a Microsoft.Other/kind", "three, a " + ML):
        assert "STOP, not known under which identity it runs: " + word in flat(said), said


def test_the_lists_of_kinds_do_not_overlap_and_each_kind_is_asked_in_its_version():
    text = SCRIPT.read_text()
    never = re.findall(r"'(Microsoft\.[A-Za-z/]+)'", re.search(r"^\$Never = @\((.*?)\)$", text, re.M | re.S)[1])
    asked, whole = (dict(re.findall(r"'(Microsoft\.[A-Za-z/]+)' = '([^']+)'", text.partition(f"${n} = [ordered]@{{")[2].partition(" }\n")[0])) for n in ("AskItself", "Whole"))
    assert asked == {k: v for k, (v, _) in ANSWERS.items()} and list(whole) == list(asked) and len(asked) == 11
    assert len(never) == len(set(never)) == 18 and not set(never) & set(asked)
    assert {k for k, v in asked.items() if "preview" in v} == {"Microsoft.KeyVault/vaults", "Microsoft.Insights/actionGroups"}
    assert not [k for k in [*never, *asked] if k.lower().startswith(("microsoft.servicefabric/", "microsoft.blueprint/", "microsoft.machinelearningservices/"))]


def each(**more):
    return [{"id": f"/x/{n}", "name": f"{n}", "type": k, **more} for n, k in enumerate(ANSWERS)]


def test_a_whole_answer_of_each_kind_without_an_identity_permits_the_plan(run):
    st = {**state(), "others": each()}
    code, _, said = run(st, "rights")
    plan = run.file("rights", "plan")
    assert code == 0 and [x["kind"] for x in json.loads(Path(plan[1]).read_text())["facts"]["withoutIdentity"]] == [x["type"] for x in sorted(each(), key=lambda o: o["id"])], said
    code, same, said = run.apply(st, "rights", plan)
    assert code == 0 and same["writes"], said


STORAGE = "Microsoft.Storage/storageAccounts"
LACKS = [("Microsoft.App/containerApps", ".template"), ("Microsoft.App/jobs", ".environmentId"), ("Microsoft.App/managedEnvironments", ".defaultDomain"), ("Microsoft.CognitiveServices/accounts", "kind"),
         ("Microsoft.ContainerRegistry/registries", ".loginServer"), ("Microsoft.Insights/metricAlerts", ".criteria"), ("Microsoft.Insights/scheduledQueryRules", ".enabled"), ("Microsoft.OperationalInsights/workspaces", ".customerId"),
         ("Microsoft.KeyVault/vaults", ".tenantId"), ("Microsoft.Insights/actionGroups", ".groupShortName"), *((STORAGE, w) for w in ("name", "location", "properties", "sku", ".provisioningState"))]


@pytest.mark.parametrize("kind, more", [*((k, {"lacks": [w]}) for k, w in LACKS), (STORAGE, {"lacks": ["name", "location", "sku", "kind", "properties"]}), (STORAGE, {"instead": {"properties": []}}),
                                        (STORAGE, {"instead": {"properties": None}}), (STORAGE, {"instead": {"name": "another"}})])
def test_an_answer_that_is_not_whole_stops_every_change(run, kind, more):
    """Without an identity in it, it proves nothing: neither for a new plan nor for one that is approved already."""
    one = {"id": "/x/vm", "name": "vm", "type": kind}
    assert run({**state(), "others": [one]}, "rights")[0] == 0
    plan, st = run.file("rights", "plan"), {**state(), "others": [{**one, **more}]}
    code, same, said = run(st, "rights")
    assert code != 0 and same["writes"] == [] and f"the answer of vm, a {kind}, is not whole" in flat(said), said
    code, same, said = run.apply(st, "rights", plan)
    assert code != 0 and same["writes"] == [] and "is not whole" in flat(said), said


def test_the_script_asks_for_the_powershell_that_it_needs():
    """``ConvertFrom-Json -DateKind`` came with 7.5; an older one is refused by PowerShell itself, before the first read."""
    text = SCRIPT.read_text()
    assert text.startswith("#Requires -Version 7.5\n") and "-DateKind String" in text


def test_the_script_names_exactly_this_check():
    assert sha256(SCRIPT.with_name("check.py").read_bytes()).hexdigest() in SCRIPT.read_text()
