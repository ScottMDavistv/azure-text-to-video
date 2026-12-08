"""R4 A18 (round 3, D44): plan and check the private-network window by exact ID.

Offline only. Reads JSON that owner scripts capture with read-only `az` commands;
makes no Azure call and deletes nothing. Every check prints one JSON document:
PASS (exit 0) or REFUSED (exit 1). A refusal means HOLD.

Each input file is read once; its sha256 is computed from the same bytes that are
parsed. Every PASS carries runId, planSha256 and the digests of its inputs. Every
receipt the tool consumes (positional or nested inside a capture) must carry the
exact planSha256 of the plan file it is checked against (verdict edf79a4 M4).

Round 3 answers ChatGPT verdict edf79a4 (H1-H4, M1-M6, L1, Q1-Q3):
- H1 stages: verify-network (zero grants expected) -> check-whatif-roles (consumes
  the network PASS; principals from exact identity GETs) -> verify-roles (grants,
  read-back scopes, effective inventory) -> verify-full (apps). Each apply's
  template and parameter bytes are bound to the preview they were approved on (M1).
- H2 teardown: an owned grant needs the exact principal, role, scope, no condition
  and the run marker; the principal inventory must EQUAL the owned grants; group
  bodies are bound by ID and type; children are read per parent and a present
  parent without a complete child listing is unknown; the run's table needs an
  exact-ID create record.
- H3 rollback is a receipt chain: public-restored needs nothing; old-path-proven
  needs the writer-fenced (quiesce) PASS and the public-restored PASS, and proves
  the old route while Studio still points where it pointed; studio-restored needs
  that proof; teardown-ready needs studio-restored. verify-smoke proves the private
  Studio/API journey and off-IP denial before the old route is closed (Q3).
- H4 apps: identity type UserAssigned only, AZURE_CLIENT_ID equal to the window
  identity's client ID, registry pull by that identity, no secrets or secretRefs,
  the active revision, allow-only owner /32 ingress, the Entra settings, CORS.
- M2 probes: authenticated baselines must be 2xx; both ACR hosts are connected to;
  rows are unique and bound to one probe execution that started after the public-off
  configuration read-back (verify-public-off).
- M3 restore: the old job set equals a complete inventory of the old environment;
  triggers must be concrete; `n/a-route-off` only when the snapshot shows the route off.
- M5 identities: a ResourceGroupNotFound identity read counts as absent only when the
  group itself reads back absent; principals are persisted by verify-network and by
  teardown-ready; "never created" needs proof, otherwise unknown.
- M6 every ARM body is bound to its exact expected ID and type; duplicates refuse.
- L1 one grant-absence rule everywhere: 404 with a code in GRANT_GONE.

Subcommands (R = receipt, C = capture, B = raw bytes):
  plan SUBSCRIPTION_ID WINDOW_END_UTC INPUTS.json               -> PLAN.json (stdout)
  preflight PLAN B_SNAPSHOT C
  check-whatif-network PLAN WHATIF B_TEMPLATE B_PARAMS
  verify-network PLAN R_WHATIF_NETWORK B_TEMPLATE B_PARAMS C
  check-whatif-roles PLAN R_NETWORK WHATIF B_TEMPLATE B_PARAMS
  verify-roles PLAN R_NETWORK R_WHATIF_ROLES B_TEMPLATE B_PARAMS C
  verify-full PLAN R_ROLES C
  verify-smoke PLAN R_FULL C
  verify-public-off PLAN R_SMOKE B_SNAPSHOT C
  verify-probe PLAN R_FULL R_SMOKE R_PUBLIC_OFF C_PROBE C_OUTSIDE
  verify-quiesce PLAN C
  gate-old-intake PLAN R_PUBLIC_RESTORED C
  verify-restore PLAN B_SNAPSHOT C          (stage in C: public-restored | old-path-proven |
                                              studio-restored | acr-sku-restored)
  teardown-ready PLAN R_PREFLIGHT R_RESTORE C
  verify-gone PLAN R_PREFLIGHT R_TEARDOWN C
  complete PLAN R_RESTORE R_GONE R_EVIDENCE

Round 4 answers ChatGPT verdict edf7fd9 (R3-01..R3-11) and Scott's D73/D74: a hash-chained run
journal binds the Studio switch, the smoke receipt and the writer fence to the mutations around them;
old intake reopens only behind a gate receipt; teardown needs every deployment terminal, agreeing
listings, and holds the run's table for Scott; restore evidence is projected from raw ARM reads; forward
work stops 2 hours before the window ends.

The capture keys each subcommand reads are listed in docs/release-4-private-network.md §5.
"""
import datetime
import hashlib
import urllib.parse
import ipaddress
import json
import re
import sys
import uuid

RELEASE_TAG = "r4-a18"
LOCATION = "eastus"
SHARED_GROUP = "rg-textvideo-dev"
WINDOW_GROUP = "rg-textvideo-r4-window"
PLATFORM_GROUP = "rg-textvideo-r4-window-infra"
STORAGE = "sttextvideo1794671698"
VAULT = "kv-textvideo-1794671698"
REGISTRY = "acrtextvideo1794671698"
REGISTRY_SERVER = f"{REGISTRY}.azurecr.io"
LOG_ANALYTICS = "log-textvideo-dev"
VNET = "vnet-textvideo-r4-window"
ADDRESS_SPACE = "10.40.0.0/16"
CAE_PREFIX = "10.40.0.0/23"
PE_PREFIX = "10.40.4.0/24"
ENDPOINT_SUBNET = ipaddress.ip_network(PE_PREFIX)
ENDPOINT_GROUPS = ("blob", "table", "queue", "vault", "registry")
ZONES = {"blob": "privatelink.blob.core.windows.net",
         "table": "privatelink.table.core.windows.net",
         "queue": "privatelink.queue.core.windows.net",
         "vault": "privatelink.vaultcore.azure.net",
         "registry": "privatelink.azurecr.io"}
# A records the zone groups create, per zone (provider-managed children).
RECORD_NAMES = {"blob": {STORAGE}, "table": {STORAGE}, "queue": {STORAGE}, "vault": {VAULT},
                "registry": {REGISTRY, f"{REGISTRY}.{LOCATION}.data"}}
FQDNS = {"blob": [f"{STORAGE}.blob.core.windows.net"], "table": [f"{STORAGE}.table.core.windows.net"],
         "queue": [f"{STORAGE}.queue.core.windows.net"], "vault": [f"{VAULT}.vault.azure.net"],
         "registry": [f"{REGISTRY}.azurecr.io", f"{REGISTRY}.{LOCATION}.data.azurecr.io"]}
API_APP = "Microsoft.App/containerApps/ca-textvideo-api-priv"
WORKER_JOB = "Microsoft.App/jobs/caj-textvideo-synthetic-priv"
PROBE_JOB = "Microsoft.App/jobs/caj-textvideo-r4-probe"
PAID_SWITCHES = ("ENABLE_FAL_ONE_CLIP", "ENABLE_LIVE_VIDEO_RENDERING", "ENABLE_ONE_CLIP_INTAKE",
                 "ENABLE_ONE_CLIP_PILOT_READINESS", "ENABLE_ONE_CLIP_SETTLEMENT", "ENABLE_PAID_FAL_WORKER",
                 "ENABLE_PAID_STUDIO_REQUESTS")
FORBIDDEN_ENV = ("FAL_API_KEY", "FAL_BILLING_KEY", "FAL_KEY", "API_ACCESS_TOKEN",
                 "AZURE_JOBS_QUEUE")  # L-17: the protected shared queue is never named in the window
# D11 / Entra, pinned identically in infra/backend-app.bicep.
ENTRA_TENANT = "773e9051-c546-4b75-9432-90f4f8242660"
API_CLIENT_ID = "a5a09b74-aead-455f-9de7-9b844c8a8465"
STUDIO_ORIGIN = "http://localhost:5173"
ENTRA_ENV = {"REQUIRE_JOB_API_AUTH": "true", "ALLOW_UNAUTHENTICATED_DEV": "false",
             "ENABLE_PROJECT_ROUTES": "true", "ENABLE_AUTHENTICATED_VIDEO_JOBS": "true",
             "PROJECT_OIDC_ISSUER": f"https://login.microsoftonline.com/{ENTRA_TENANT}/v2.0",
             "PROJECT_OIDC_JWKS_URL": f"https://login.microsoftonline.com/{ENTRA_TENANT}/discovery/v2.0/keys",
             "PROJECT_OIDC_AUDIENCE": API_CLIENT_ID,
             "ENABLE_SYNTHETIC_VIDEO_DISPATCH": "true", "ENABLE_VIDEO_DOWNLOADS": "true"}

BLOB_CONTRIBUTOR = "ba92f5b4-2d11-453d-a403-e96b0029c9fe"
BLOB_READER = "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1"
TABLE_CONTRIBUTOR = "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"
QUEUE_SENDER = "c6a89b2d-59bc-44d0-9896-0f6e12d7b80a"
QUEUE_CONTRIBUTOR = "974c5e8b-45b9-4653-ba55-5f855dd0fb88"
ACR_PULL = "7f951dda-4ed3-4680-a7ca-43fe172d538d"
ASSIGNMENTS = {
    "apiTable": ("api", TABLE_CONTRIBUTOR, "table"),
    "apiQueueSend": ("api", QUEUE_SENDER, "queue"),
    "apiBlobRead": ("api", BLOB_READER, "blob"),
    "apiAcrPull": ("api", ACR_PULL, "registry"),
    "workerQueue": ("worker", QUEUE_CONTRIBUTOR, "queue"),
    "workerBlob": ("worker", BLOB_CONTRIBUTOR, "blob"),
    "workerTable": ("worker", TABLE_CONTRIBUTOR, "table"),
    "workerAcrPull": ("worker", ACR_PULL, "registry"),
}
TYPES = {
    "group": "Microsoft.Resources/resourceGroups",
    "identity": "Microsoft.ManagedIdentity/userAssignedIdentities",
    "vnet": "Microsoft.Network/virtualNetworks",
    "subnet": "Microsoft.Network/virtualNetworks/subnets",
    "nsg": "Microsoft.Network/networkSecurityGroups",
    "zone": "Microsoft.Network/privateDnsZones",
    "link": "Microsoft.Network/privateDnsZones/virtualNetworkLinks",
    "recordA": "Microsoft.Network/privateDnsZones/A",
    "recordSOA": "Microsoft.Network/privateDnsZones/SOA",
    "endpoint": "Microsoft.Network/privateEndpoints",
    "zoneGroup": "Microsoft.Network/privateEndpoints/privateDnsZoneGroups",
    "nic": "Microsoft.Network/networkInterfaces",
    "environment": "Microsoft.App/managedEnvironments",
    "containerApp": "Microsoft.App/containerApps",
    "revision": "Microsoft.App/containerApps/revisions",
    "job": "Microsoft.App/jobs",
    "execution": "Microsoft.App/jobs/executions",
    "grant": "Microsoft.Authorization/roleAssignments",
    "container": "Microsoft.Storage/storageAccounts/blobServices/containers",
    "table": "Microsoft.Storage/storageAccounts/tableServices/tables",
    "queue": "Microsoft.Storage/storageAccounts/queueServices/queues",
    "operation": "Microsoft.Resources/deployments/operations",
}
GUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
RUN_RE = re.compile(r"^[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
DIGEST_IMAGE_RE = re.compile(rf"^{REGISTRY}\.azurecr\.io/[a-z0-9-]+@sha256:[0-9a-f]{{64}}$")
NOT_FOUND = {"RoleAssignmentNotFound", "ResourceNotFound", "ContainerNotFound", "QueueNotFound",
             "TableNotFound", "ResourceGroupNotFound", "ParentResourceNotFound"}
# L1: ONE grant-absence rule, used by preflight, teardown-ready and verify-gone alike: a 404
# with any of these codes. The code can change once the parent scope is gone, so a grant is
# never pinned to its preflight code. Data scopes and groups stay pinned to their exact code.
GRANT_GONE = frozenset({"RoleAssignmentNotFound", "ResourceNotFound", "ParentResourceNotFound"})
TERMINAL_EXECUTION = {"Succeeded", "Failed", "Stopped"}
MAX_WINDOW = datetime.timedelta(hours=24)
# D74 (Scott, 2026-12-04): forward work stops 2 hours before windowEndUtc so rollback and teardown
# finish inside the window; a window must therefore leave at least 1 hour of forward time.
ROLLBACK_RESERVE = datetime.timedelta(hours=2)
MIN_WINDOW = ROLLBACK_RESERVE + datetime.timedelta(hours=1)
TERMINAL_DEPLOYMENT = {"Succeeded", "Failed", "Canceled"}
# Run journal (round 4): every mutation the runner makes is journaled as intent, then done, in a
# hash chain. The checker uses it to bind fences, Studio switches and smoke to the mutations around them.
JOURNAL_KINDS = {
    "group-create", "network-apply", "acr-premium", "roles-apply", "apps-apply", "owner-seed", "job-start",
    "studio-switch", "smoke", "old-close", "public-off", "probe", "writer-quiesce", "public-restore",
    "old-intake-gate", "old-reopen", "old-path-proof", "studio-restore", "delete-grant", "delete-scope",
    "delete-group", "delete-endpoint", "acr-restore", "owner-table-decision", "evidence-check", "reconcile", "old-route-verified",
    "rollback-start"}
MUTATIONS = JOURNAL_KINDS - {"smoke", "probe", "old-intake-gate", "old-path-proof", "owner-table-decision",
                             "evidence-check", "reconcile", "old-route-verified", "rollback-start"}
# Round-7 pre-review H-1: owner configuration and data-plane writes have no ARM operation or activity-log row, so an
# unknown attempt on them is settled by a fresh read of the target after the attempt (`observed`).
OBSERVED_KINDS = {"studio-switch", "studio-restore", "owner-seed"}
# Round 8 (R7-04, Scott: separate attempt types): a job launch is its own forward attempt, never `observed`; it is
# settled only by its execution, read by exact ID and terminal.
TERMINAL_EXECUTION = {"Succeeded", "Failed", "Stopped"}  # round 10: Degraded is not proof of completion
TERMINAL_OPERATION = {"Succeeded", "Failed", "Canceled"}
DESTRUCTIVE = {"delete-grant", "delete-scope", "delete-group", "delete-endpoint"}
# D126: window one never deletes the window group; cleanup is per resource.
WINDOW_ONE_DESTRUCTIVE = {"delete-grant", "delete-scope", "delete-endpoint"}
# Round 7 (R6-02, Scott: explicit record): rollback work needs the one-way rollback-start record first.
ROLLBACK_MUTATIONS = {"writer-quiesce", "public-restore", "old-reopen", "studio-restore", "delete-grant",
                      "delete-scope", "delete-group", "delete-endpoint", "acr-restore"}
# Round 5 (R4-10): forward mutations may not be dispatched at or after stopNewWorkUtc.
FORWARD_MUTATIONS = {"group-create", "network-apply", "acr-premium", "roles-apply", "apps-apply", "owner-seed", "job-start",
                     "studio-switch", "old-close", "public-off"}
# Round 5 (R4-01): which pinned deployments each deployment mutation may dispatch.
DEPLOYMENT_KINDS = {"network-apply": ("network",), "roles-apply": ("roles",), "apps-apply": ("api", "worker", "probe")}
SHA_RE = re.compile(r"[0-9a-f]{64}")
EVIDENCE_MANIFEST = "9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e"


class Refused(Exception):
    pass


def _k(resource_id):
    return resource_id.rstrip("/").lower()


def _group_id(sub, group):
    return f"/subscriptions/{sub}/resourceGroups/{group}"


def _rid(sub, group, provider_path):
    return f"{_group_id(sub, group)}/providers/{provider_path}"


def _check_id(value, what):
    if not isinstance(value, str) or not value.startswith("/subscriptions/"):
        raise Refused(f"{what} must be a full resource ID")
    return value


def _utc(text, what):
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text):
        raise Refused(f"{what} must be YYYY-MM-DDTHH:MM:SSZ")
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        raise Refused(f"{what} is not a real UTC instant") from None


def canonical_sha(value):
    """The digest one receipt uses to name another: sha256 of sorted, compact JSON (round 4, R3-08/R3-10)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


ENTRY_KEYS = {"seq", "kind", "phase", "atUtc", "detail", "prevSha256"}
RECORD_DETAIL_SHA = {"smoke": "receiptSha256", "old-intake-gate": "gateReceiptSha256", "old-path-proof": "rowsSha256",
                     "old-route-verified": "readSha256"}


def _sha_ok(value):
    return isinstance(value, str) and bool(SHA_RE.fullmatch(value))


def _entry_shape(e, i):
    """L-44 / R5-09: the same shape rules as docs/a18-run-journal.schema.json, checked at checker ingress."""
    if not isinstance(e, dict) or not ENTRY_KEYS <= set(e) or set(e) - ENTRY_KEYS - {"outcome"} or \
            not isinstance(e["detail"], dict) or not isinstance(e["seq"], int) or isinstance(e["seq"], bool):
        raise Refused(f"Run journal entry {i} does not have the frozen entry shape (L-44)")
    if e["kind"] not in JOURNAL_KINDS or e["phase"] not in ("intent", "done"):
        raise Refused(f"Run journal entry {i} has an unknown kind or phase")
    if (e["phase"] == "intent") == ("outcome" in e):
        raise Refused(f"Run journal entry {i}: an intent has no outcome and a done always has one (L-44)")
    d, kind = e["detail"], e["kind"]
    if kind in RECORD_DETAIL_SHA and not _sha_ok(d.get(RECORD_DETAIL_SHA[kind])):
        raise Refused(f"Run journal entry {i}: {kind} must name {RECORD_DETAIL_SHA[kind]} (L-44)")
    if kind == "owner-table-decision" and (d.get("decision") != "keep" or not isinstance(d.get("resourceId"), str)
                                           or not d["resourceId"].startswith("/subscriptions/")):
        raise Refused(f"Run journal entry {i}: an owner decision is keep for an exact resource ID (L-44)")
    if kind == "studio-switch" and not ({"from", "to"} <= set(d)):
        raise Refused(f"Run journal entry {i}: a Studio switch names from and to (L-44)")


def _journal(plan, journal):
    """The runner's hash-chained run journal (frozen schema: docs/a18-run-journal.schema.json).
    - Top level exactly {runId, entries}. Entry n has seq n, a UTC time not earlier than entry n-1, a known
      kind, phase intent|done, and prevSha256 = canonical_sha(entry n-1) (entry 1: sha256("a18-journal:" +
      runId)). Shapes as in the schema (L-44).
    - Serial: one mutation in flight at a time. Only mutations have an intent; records are a single done
      with outcome ok.
    - Round 6 (R5-01): every dispatch is an ATTEMPT. Its intent names a unique detail.attemptId (sent to
      Azure as the client request ID) and its exact detail.target (a pinned deployment ID for applies,
      otherwise the exact resource ID or "studio-origin"); its done repeats both and may add the returned
      detail.operationId. A done `unknown` carries the fresh read's digest and time; THAT ATTEMPT stays
      unresolved until a `reconcile` for the same attemptId and target: disposition `terminal` with the
      attempt's operationId, or `not-sent` with the read digest of the evidence that it never reached Azure.
      A later success on the same resource does not settle an earlier attempt.
    - R4-10: a forward mutation intent at or after stopNewWorkUtc is refused.
    - Round 7 (R6-02; Scott: rollback-start is an explicit record): the rollback begins with ONE `rollback-start`
      record, journaled before any rollback mutation or gate, even when the writer is already stopped. It is
      one-way: after it no forward mutation may be dispatched; before it no rollback mutation or gate.
    - Round 7 (R6-01): `not-sent` needs the unknown done to say the request was never written
      (detail.sendState "unsent") and to carry no operationId; a missing activity-log row is not proof. A terminal
      reconcile names the done's own operationId, or, if the response was lost, an operationId recovered by a
      positive activity-log match on the attempt's client request ID (detail.activityLogSha256). An operationId
      belongs to one attempt only.
    - Round-7 pre-review H-1: an unknown Studio switch/restore or owner seed (no ARM operation, no activity log) is
      reconciled `observed`: a fresh read of the target taken after the unknown done (detail.readAtUtc), naming
      detail.observedState applied | not-applied. Not available for ARM kinds.
    - Round-6 pre-review H-1: an old-reopen intent needs a journaled old-intake gate with nothing since it but
      old-reopen, reconcile and old-route-verified entries (so no reopen precedes a gate, and every reopen
      follows the newest gate).
    - Round-6 pre-review M-1: a terminal reconcile carries the attempt's own operationId when its done named one."""
    if not isinstance(journal, dict) or set(journal) != {"runId", "entries"} or journal["runId"] != plan["runId"] or \
            not isinstance(journal["entries"], list):
        raise Refused("Run journal is not this run's, or has extra top-level keys (L-44)")
    prev, last, out, open_intent = hashlib.sha256(f"a18-journal:{plan['runId']}".encode()).hexdigest(), None, [], {}
    stop = _utc(plan["stopNewWorkUtc"], "stopNewWorkUtc")
    attempts, pending, rollback, op_owner, exec_owner = {}, {}, False, {}, {}
    acknowledged_launches = {}
    for i, e in enumerate(journal["entries"], start=1):
        _entry_shape(e, i)
        if e["seq"] != i or e["prevSha256"] != prev:
            raise Refused(f"Run journal entry {i} is out of sequence or unchained")
        at = _utc(e.get("atUtc"), f"journal entry {i} atUtc")
        if last is not None and at < last:
            raise Refused(f"Run journal entry {i} goes back in time")
        detail = e["detail"]
        if e["phase"] == "intent":
            if e["kind"] not in MUTATIONS:  # pre-review M3: records never have an intent that could stay open
                raise Refused(f"Run journal entry {i}: {e['kind']} is a record, not a mutation; it has no intent")
            if open_intent:  # pre-review H2: the runner is serial; one mutation in flight at a time
                raise Refused(f"Run journal entry {i} starts {e['kind']} while {sorted(open_intent)[0]} is in flight;"
                              " reconcile it first")
            _dispatch_target(plan, e["kind"], detail.get("target"), i)
            aid = detail.get("attemptId")
            if not isinstance(aid, str) or not aid or aid in attempts:
                raise Refused(f"Run journal entry {i}: every dispatch needs its own unique attemptId (R5-01)")
            if e["kind"] in FORWARD_MUTATIONS and at >= stop:
                raise Refused(f"Run journal entry {i} dispatches forward work at or after stopNewWorkUtc (R4-10)")
            if e["kind"] in FORWARD_MUTATIONS and rollback:
                raise Refused(f"Run journal entry {i} dispatches forward work after the rollback began (H-2, R6-02)")
            if e["kind"] in ROLLBACK_MUTATIONS and not rollback:
                raise Refused(f"Run journal entry {i} dispatches rollback work before the rollback-start record"
                              " (R6-02)")
            if e["kind"] == "old-reopen":
                gates = [n for n, x in enumerate(out) if x["kind"] == "old-intake-gate"]
                if not gates or any(x["kind"] not in ("old-reopen", "reconcile", "old-route-verified")
                                    for x in out[gates[-1] + 1:]):
                    raise Refused(f"Run journal entry {i} reopens old intake without a journaled gate after the last"
                                  " other work (H-1, R4-02)")
            attempts[aid] = e
            open_intent[e["kind"]] = e
        elif e["kind"] in MUTATIONS:
            intent = open_intent.pop(e["kind"], None)
            if intent is None or e["outcome"] not in ("ok", "failed", "unknown"):
                raise Refused(f"Run journal entry {i} completes a mutation that was never journaled as intent")
            if detail.get("target") != intent["detail"].get("target") or \
                    detail.get("attemptId") != intent["detail"].get("attemptId"):
                raise Refused(f"Run journal entry {i} completes a different target or attempt than its intent (R5-01)")
            if "operationId" in detail and (not isinstance(detail["operationId"], str) or not detail["operationId"]):
                raise Refused(f"Run journal entry {i}: operationId must be the attempt's operation reference")
            if "operationId" in detail:
                if op_owner.setdefault(detail["operationId"], detail["attemptId"]) != detail["attemptId"]:
                    raise Refused(f"Run journal entry {i}: operationId already belongs to another attempt (R6-01)")
            if e["kind"] == "job-start" and e["outcome"] == "ok" and \
                    not _k(str(detail.get("executionId") or "")).startswith(_k(plan["probeJob"]) + "/executions/"):
                raise Refused(f"Run journal entry {i}: a started job names its exact execution (R7-04)")
            if e["kind"] == "job-start" and "executionId" in detail and \
                    exec_owner.setdefault(_k(str(detail["executionId"])), detail["attemptId"]) != detail["attemptId"]:
                raise Refused(f"Run journal entry {i}: that execution belongs to another launch (M-2)")
            if "sendState" in detail and detail["sendState"] not in ("unsent", "sent"):
                raise Refused(f"Run journal entry {i}: sendState is unsent or sent (R6-01)")
            if e["kind"] in DEPLOYMENT_KINDS and detail.get("sendState") == "unsent" and (
                    e["outcome"] == "ok" or "operationId" in detail or "rejection" in detail):
                raise Refused(f"Run journal entry {i}: an unsent deployment has contradictory dispatch evidence (R6-01)")
            if e["kind"] == "job-start" and e["outcome"] == "ok":
                acknowledged_launches[detail["attemptId"]] = e
            if e["kind"] == "job-start" and e["outcome"] == "failed" and \
                    ("executionId" in detail or
                     (detail.get("sendState") == "unsent" and "operationId" in detail) or
                     not (detail.get("sendState") == "unsent" or
                          _launch_rejected(plan, detail["attemptId"], detail, detail.get("operationId")))):
                raise Refused(f"Run journal entry {i}: a failed launch needs proof it was never sent or that ARM"
                              " rejected this exact start with no execution; otherwise journal it unknown (R9-04)")
            if e["outcome"] == "unknown":
                if not _sha_ok(detail.get("readSha256")) or \
                        _utc(detail.get("readAtUtc"), f"journal entry {i} readAtUtc") > at:
                    raise Refused(f"Run journal entry {i}: an unknown outcome must name the fresh read's digest and"
                                  " time (R4-01)")
                pending[detail["attemptId"]] = e
        elif e["kind"] == "reconcile" and (
                pending.get(detail.get("attemptId")) or acknowledged_launches.get(detail.get("attemptId")) or {}
        ).get("kind") == "job-start":
            # Round 10 (R9-04, D126): a launch and its execution are tracked separately. An unknown launch
            # settles only on (a) the exact terminal execution GET, with its end time, of the execution this
            # launch created, (b) ARM's rejection of this exact start with no execution, or (c) not-sent.
            aid, disposition = detail["attemptId"], detail.get("disposition")
            completed = pending.get(aid) or acknowledged_launches.get(aid)
            done = completed["detail"]
            if detail.get("target") != done.get("target"):
                raise Refused(f"Run journal entry {i}: launch evidence targets a different job")
            acknowledged = aid in acknowledged_launches
            if acknowledged and (disposition != "execution-terminal" or
                                 at <= _utc(completed["atUtc"], "acknowledgement atUtc")):
                raise Refused(f"Run journal entry {i}: acknowledged launch needs a later exact terminal read")
            if e["outcome"] != "ok" or not _sha_ok(detail.get("readSha256")):
                raise Refused(f"Run journal entry {i}: a launch reconcile names its read digest")
            if disposition == "execution-terminal":
                ex = detail.get("executionRead")
                eid = _k(str((ex or {}).get("id") or "")) if isinstance(ex, dict) else ""
                if not isinstance(ex, dict) or not eid.startswith(_k(plan["probeJob"]) + "/executions/") or \
                        ex.get("status") not in TERMINAL_EXECUTION or \
                        detail.get("readSha256") != canonical_sha(ex) or \
                        (done.get("executionId") is not None and _k(str(done["executionId"])) != eid) or \
                        not _utc(attempts[aid]["atUtc"], "launch atUtc") <= \
                        _arm_time(ex.get("startTime"), "execution startTime") <= \
                        _arm_time(ex.get("endTime"), "execution endTime") <= at:
                    raise Refused(f"Run journal entry {i}: a launch settles on its own execution's exact terminal"
                                  " read, started at or after the launch and ended (R9-04)")
                if exec_owner.setdefault(eid, aid) != aid:
                    raise Refused(f"Run journal entry {i}: that execution belongs to another launch (M-2)")
            elif disposition == "rejected":
                if done.get("executionId") is not None or not _launch_rejected(plan, aid, detail, done.get("operationId")):
                    raise Refused(f"Run journal entry {i}: a rejection settles a launch only with ARM's rejection of"
                                  " this exact start and no recorded execution (R9-04)")
            elif disposition == "not-sent":
                if done.get("operationId") is not None or done.get("executionId") is not None or \
                        done.get("sendState") != "unsent":
                    raise Refused(f"Run journal entry {i}: not-sent needs the request recorded as never written (R6-01)")
            else:
                raise Refused(f"Run journal entry {i}: a launch settles only as execution-terminal, rejected or"
                              " not-sent (R9-04)")
            if acknowledged:
                del acknowledged_launches[aid]
            else:
                del pending[aid]
        elif e["kind"] == "reconcile":
            aid, disposition = detail.get("attemptId"), detail.get("disposition")
            if aid not in pending or detail.get("target") != pending[aid]["detail"]["target"]:
                raise Refused(f"Run journal entry {i} reconciles an attempt with no unknown outcome pending (R5-01)")
            done = pending[aid]["detail"]
            known_op = done.get("operationId")
            # Round-9 pre-review H-1: a terminal reconcile records the operation's terminal status, so a failed
            # delete can be retried and a succeeded one can't be repeated.
            if disposition == "terminal" and detail.get("operationStatus") not in TERMINAL_OPERATION:
                raise Refused(f"Run journal entry {i}: a terminal reconcile records operationStatus"
                              " Succeeded, Failed or Canceled (H-1)")
            ev0 = detail.get("activityLogEvent")
            if ev0 is not None and (not isinstance(ev0, dict) or ev0.get("clientRequestId") != aid or
                                    _k(str(ev0.get("resourceId") or "")) != _k(str(detail.get("target") or "")) or
                                    ev0.get("operationId") != detail.get("operationId") or
                                    detail.get("activityLogSha256") != canonical_sha(ev0) or
                                    ev0.get("status") != detail.get("operationStatus")):
                raise Refused(f"Run journal entry {i}: the activity-log event must be this attempt's, for the named"
                              " operation, with the recorded status (M-2)")
            if disposition == "terminal" and known_op is not None and detail.get("operationId") != known_op:
                raise Refused(f"Run journal entry {i}: a terminal reconcile names a different operation than its"
                              " attempt (M-1)")
            if disposition == "terminal" and known_op is None:
                # R7-05: the recovered operation's evidence is the matching activity-log event itself: this
                # attempt's client request ID, the named operation, a terminal status; the digest names that event.
                ev = detail.get("activityLogEvent")
                if not isinstance(ev, dict) or ev.get("clientRequestId") != aid or \
                        _k(str(ev.get("resourceId") or "")) != _k(str(detail.get("target") or "")) or \
                        ev.get("operationId") != detail.get("operationId") or \
                        ev.get("status") not in TERMINAL_OPERATION or \
                        detail.get("activityLogSha256") != canonical_sha(ev):
                    raise Refused(f"Run journal entry {i}: a recovered operationId needs the matching terminal"
                                  " activity-log event for this attempt's client request ID (R6-01, R7-05)")
                if op_owner.setdefault(detail.get("operationId"), aid) != aid:
                    raise Refused(f"Run journal entry {i}: operationId already belongs to another attempt (R6-01)")
            if disposition == "observed":
                read_at = detail.get("readAtUtc")
                if pending[aid]["kind"] not in OBSERVED_KINDS or detail.get("observedState") not in \
                        ("applied", "not-applied") or not isinstance(read_at, str) or \
                        not _utc(pending[aid]["atUtc"], "done atUtc") < _utc(read_at, f"journal entry {i} readAtUtc") <= at:
                    raise Refused(f"Run journal entry {i}: observed is only for owner-configuration and data-plane"
                                  " attempts, with a fresh read after the attempt and its observed state (H-1)")
            if disposition == "not-sent" and (known_op is not None or done.get("sendState") != "unsent"):
                raise Refused(f"Run journal entry {i}: not-sent needs the request recorded as never written and no"
                              " operation reference; otherwise the attempt may have reached Azure (R6-01)")
            if e["outcome"] != "ok" or not _sha_ok(detail.get("readSha256")) or \
                    disposition not in ("terminal", "not-sent", "observed") or \
                    (disposition == "terminal" and (not isinstance(detail.get("operationId"), str) or
                                                    not detail["operationId"])):
                raise Refused(f"Run journal entry {i}: a reconcile names the attempt, its read digest, and either"
                              " terminal with the attempt's operationId or not-sent (R5-01)")
            del pending[aid]
        elif e["outcome"] != "ok":
            raise Refused(f"Run journal entry {i}: a {e['kind']} record must have outcome ok (R4-08)")
        elif e["kind"] == "rollback-start":
            if rollback or open_intent:
                raise Refused(f"Run journal entry {i}: rollback-start is journaled once, with nothing in flight (R6-02)")
            rollback = True
        elif e["kind"] == "old-intake-gate" and not rollback:
            raise Refused(f"Run journal entry {i}: a gate before the rollback-start record (R6-02)")
        last, prev = at, canonical_sha(e)
        out.append(dict(e, at=at))
    return out, prev, {k: v["seq"] for k, v in open_intent.items()}


def _dispatch_target(plan, kind, target, i):
    if not isinstance(target, str) or not target:
        raise Refused(f"Run journal entry {i}: a {kind} intent must name its exact target (R4-01)")
    if kind == "job-start" and _k(target) != _k(plan["probeJob"]):
        raise Refused(f"Run journal entry {i}: job-start targets only the planned probe job (R7-04)")
    if kind in DEPLOYMENT_KINDS and _k(target) not in {_k(plan["deployments"][n]) for n in DEPLOYMENT_KINDS[kind]}:
        raise Refused(f"Run journal entry {i}: {kind} targets an unpinned deployment (R4-01)")


def _unresolved(journal):
    """R5-01: ATTEMPTS whose outcome is unknown and that no reconcile for that attempt has settled.
    {attemptId: seq}. A later success on the same resource is not evidence about an earlier attempt."""
    out = {}
    for e in journal:
        aid = e.get("detail", {}).get("attemptId")
        if e["phase"] != "done" or not isinstance(aid, str):
            continue
        if e["kind"] == "reconcile":
            out.pop(aid, None)
        elif e.get("outcome") == "unknown":
            out[aid] = e["seq"]
    return out


def _settled_after(journal, kinds):
    """The time of the last journal entry about any attempt of these kinds (its done or its reconcile)."""
    ids = {e["detail"].get("attemptId") for e in journal if e["kind"] in kinds and e["phase"] == "intent"}
    times = [e["at"] for e in journal if (e["kind"] in kinds and e["phase"] == "done") or
             (e["kind"] == "reconcile" and e["detail"].get("attemptId") in ids)]
    return max(times) if times else None


def _dispatched_deployments(journal):
    """R4-01 / R5-01: every pinned deployment some attempt dispatched, less attempts reconciled not-sent."""
    sent, not_sent = _deployment_attempts(journal)
    return {target for aid, target in sent.items() if aid not in not_sent}


def _deployment_validation_rejected(detail):
    """A conflict is not a no-op receipt. Exempt only the bound template validation response."""
    rejection = detail.get("rejection")
    return ("operationId" not in detail and isinstance(rejection, dict) and
            detail.get("sendState") == "sent" and rejection.get("httpStatus") == 400 and
            rejection.get("errorCode") == "InvalidTemplate" and
            rejection.get("clientRequestId") == detail.get("attemptId") and
            rejection.get("resourceId") == detail.get("target"))


def _deployment_attempts(journal):
    """Round-11 pre-review H1: (attemptId -> target, attempts that provably sent nothing)."""
    sent, not_sent = {}, set()
    for e in journal:
        d = e.get("detail", {})
        if e["kind"] in DEPLOYMENT_KINDS and e["phase"] == "intent":
            sent[d["attemptId"]] = _k(d["target"])
        elif e["kind"] == "reconcile" and d.get("disposition") == "not-sent":
            not_sent.add(d.get("attemptId"))
        elif e["kind"] in DEPLOYMENT_KINDS and e["phase"] == "done" and e.get("outcome") == "failed" and \
                (d.get("sendState") == "unsent" or
                 _deployment_validation_rejected(d)):
            not_sent.add(d.get("attemptId"))
    return sent, not_sent


def _not_sent_deployments(journal):
    """Round-6 pre-review M-2: pinned deployments targeted by an attempt reconciled not-sent."""
    targets = {e["detail"]["attemptId"]: _k(e["detail"]["target"]) for e in journal
               if e["kind"] in DEPLOYMENT_KINDS and e["phase"] == "intent"}
    return {targets[e["detail"]["attemptId"]] for e in journal if e["kind"] == "reconcile" and
            e["detail"].get("disposition") == "not-sent" and e["detail"].get("attemptId") in targets}


def _owner_ip(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, TypeError, ValueError):
        raise Refused("ownerIp must be one canonical IPv4 address (D11)") from None
    if str(ip) != value:
        raise Refused("ownerIp must be one canonical IPv4 address (D11)")
    return value


# ---------------------------------------------------------------- plan
def protected_ids(sub):
    storage = _rid(sub, SHARED_GROUP, f"Microsoft.Storage/storageAccounts/{STORAGE}")
    return {
        "sharedGroup": _group_id(sub, SHARED_GROUP),
        "storage": storage,
        "videosContainer": f"{storage}/blobServices/default/containers/videos",
        "pilotContainer": f"{storage}/blobServices/default/containers/oneclip-pilot",
        "evidenceContainer": f"{storage}/blobServices/default/containers/r3-evidence",
        "jobsTable": f"{storage}/tableServices/default/tables/VideoJobs",
        "legacyQueue": f"{storage}/queueServices/default/queues/textvideo-jobs",
        "vault": _rid(sub, SHARED_GROUP, f"Microsoft.KeyVault/vaults/{VAULT}"),
        "registry": _rid(sub, SHARED_GROUP, f"Microsoft.ContainerRegistry/registries/{REGISTRY}"),
        "logAnalytics": _rid(sub, SHARED_GROUP, f"Microsoft.OperationalInsights/workspaces/{LOG_ANALYTICS}"),
        "oldEnvironment": _rid(sub, SHARED_GROUP, "Microsoft.App/managedEnvironments/cae-textvideo-dev"),
        "oldApi": _rid(sub, SHARED_GROUP, "Microsoft.App/containerApps/ca-textvideo-api-dev"),
        "oldApiIdentity": _rid(sub, SHARED_GROUP,
                               "Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-api-dev"),
    }


def _inputs(sub, inputs):
    """Typed plan inputs: snapshot digest, rollback targets, D11 owner IP, app images."""
    if not isinstance(inputs, dict) or set(inputs) - {"snapshotSha256", "rollback", "images", "ownerIp"}:
        raise Refused("Plan inputs must hold exactly snapshotSha256, rollback, ownerIp and optional images")
    snap = inputs.get("snapshotSha256")
    if not isinstance(snap, str) or not SHA_RE.match(snap):
        raise Refused("snapshotSha256 must be the step-0 snapshot's lower-case sha256")
    owner_ip = _owner_ip(inputs.get("ownerIp"))
    rb = inputs.get("rollback")
    if not isinstance(rb, dict) or set(rb) != {"oldApi", "oldEnvironment", "oldJobs", "studioOrigin"}:
        raise Refused("rollback must hold exactly oldApi, oldEnvironment, oldJobs and studioOrigin")
    prot = protected_ids(sub)
    if _k(_check_id(rb["oldApi"], "oldApi")) != _k(prot["oldApi"]) or \
            _k(_check_id(rb["oldEnvironment"], "oldEnvironment")) != _k(prot["oldEnvironment"]):
        raise Refused("Rollback API and environment must be the pinned old resources")
    jobs = rb["oldJobs"]
    if not isinstance(jobs, list) or not jobs or len({_k(_check_id(j, "old job")) for j in jobs}) != len(jobs):
        raise Refused("oldJobs must list every old job by exact ID, at least one, no duplicates")
    shared = _k(_group_id(sub, SHARED_GROUP)) + "/providers/microsoft.app/jobs/"
    if not all(_k(j).startswith(shared) for j in jobs):
        raise Refused("Every old job must be a Container Apps job in rg-textvideo-dev")
    origin = rb["studioOrigin"]
    if not isinstance(origin, str) or not re.fullmatch(r"https://[a-z0-9.-]+(:\d+)?", origin):
        raise Refused("studioOrigin must be the old API origin recorded in the snapshot (https://host)")
    images = inputs.get("images") or {}
    if set(images) - {"api", "worker", "probe"} or \
            not all(isinstance(v, str) and DIGEST_IMAGE_RE.match(v) for v in images.values()):
        raise Refused("images may hold only api, worker and probe, each a digest-pinned image in the pinned registry")
    return snap, owner_ip, {"oldApi": rb["oldApi"], "oldEnvironment": rb["oldEnvironment"],
                            "oldJobs": sorted(jobs, key=_k), "studioOrigin": origin}, dict(sorted(images.items()))


FORWARD_ORDER = [
    "0 snapshot, plan, preflight (validates the snapshot and image set), create the empty owned window group; "
    "every mutation from here is journaled (intent, then done) in the hash-chained run journal",
    "1 check-whatif-network with the pinned deployment request (Scott approves its digests)",
    "2 ACR to Premium",
    "3 network apply with the approved request and bytes; verify-network (zero grants; principals persisted)",
    "4 check-whatif-roles (consumes the network PASS; Scott approves its digests)",
    "5 roles apply with the approved request and bytes; verify-roles (grants, scopes, effective inventory)",
    "6 apps apply (pinned api, worker and probe deployments); verify-full (D11 ingress, runtime identity, "
    "registry identity, no secrets, revision, exact app profile)",
    "7 seed the owner; journal the Studio switch (intent, then done); verify-smoke (one job created, completed "
    "and downloaded, signed in from the owner IP; off-IP denial); journal the smoke receipt BEFORE the first "
    "old-path close",
    "8 close and drain the old path; public access off; verify-public-off; inside probe and outside pairs; "
    "verify-probe. All forward work stops at stopNewWorkUtc, 2 hours before windowEndUtc (D74)",
]
TEARDOWN_ORDER = [
    "1 quiesce the window writer: stop ca-textvideo-api-priv and close its ingress, set the window worker and probe "
    "to manual, drain executions; verify-quiesce. A failed quiesce never blocks step 2",
    "2 restore public access on storage, vault and registry from the step-0 snapshot, whatever step 1 did; "
    "verify-restore (public-restored). The shared-network change is independent and always safe to revert",
    "3 gate-old-intake: a fresh writer read, converged and fenced, later than every journaled mutation with none "
    "in flight. Without that gate PASS, old intake stays fenced: HOLD",
    "4 after the gate, re-open old intake from the snapshot (old API ingress, every old job's trigger) and prove "
    "the old path's operations against the old host while Studio still points where the journal says; "
    "verify-restore (old-path-proven)",
    "5 only after that proof, restore the Studio origin; verify-restore (studio-restored). The window ends "
    "here on the verified old path (Scott, Q1)",
    "6 teardown-ready (needs studio-restored; every deployment terminal, nothing in flight): every target "
    "classified absent / owned / held / unknown, principals persisted; any unknown = HOLD, delete nothing; the "
    "run's table is held for Scott's explicit decision (D73)",
    "7 remove the temporary role grants by exact ID, each sent as pre-dispatch approved it; each reads back 404 "
    "with a grant not-found code (GRANT_GONE); an unconfirmed removal is held and reported (D130)",
    "8 nothing else is deleted in window one: the container, queue, table, endpoints, window group and platform "
    "group are kept (keptForLater) for the later A18.7 step; ACR stays Premium (D130)",
    "9 verify-gone (window one): grants absent, no grant left on either identity, kept endpoints' connections "
    "intact, protected resources and old jobs present; then evidence check 3 and complete",
]


def build_plan(sub, window_end, inputs, run_id=None, assignment_names=None, now=None):
    if not GUID_RE.match(sub or ""):
        raise Refused("Subscription ID must be a lower-case GUID")
    end = _utc(window_end, "windowEndUtc")
    if now is not None:  # only when generating; a re-check of a saved plan skips the clock
        if not (now + MIN_WINDOW <= end <= now + MAX_WINDOW):
            raise Refused("windowEndUtc must be at least 3 hours (D74: 2-hour rollback reserve plus 1 hour of work) and at most 24 hours from now")
    run_id = run_id or uuid.uuid4().hex[:12]
    if not RUN_RE.match(run_id):
        raise Refused("runId must be 12 lower-case hex characters")
    names = assignment_names or {key: str(uuid.uuid4()) for key in ASSIGNMENTS}
    if set(names) != set(ASSIGNMENTS) or not all(GUID_RE.match(v or "") for v in names.values()) \
            or len(set(names.values())) != len(ASSIGNMENTS):
        raise Refused("Assignment names must be eight distinct lower-case GUIDs, one per planned grant")
    snap, owner_ip, rollback, images = _inputs(sub, inputs)
    win = lambda path: _rid(sub, WINDOW_GROUP, path)  # noqa: E731
    prot = protected_ids(sub)
    vnet = win(f"Microsoft.Network/virtualNetworks/{VNET}")
    top = {
        "apiIdentity": win("Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-api-win"),
        "workerIdentity": win("Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-synthetic-worker"),
        "natIp": win("Microsoft.Network/publicIPAddresses/pip-textvideo-r4-nat"),
        "nat": win("Microsoft.Network/natGateways/ng-textvideo-r4-window"),
        "environmentNsg": win("Microsoft.Network/networkSecurityGroups/nsg-textvideo-r4-cae"),
        "endpointNsg": win("Microsoft.Network/networkSecurityGroups/nsg-textvideo-r4-pe"),
        "vnet": vnet,
        "environment": win("Microsoft.App/managedEnvironments/cae-textvideo-priv"),
    }
    endpoints, nics, zones, links, zone_groups = {}, {}, {}, {}, {}
    for group in ENDPOINT_GROUPS:
        endpoints[group] = win(f"Microsoft.Network/privateEndpoints/pe-textvideo-{group}")
        nics[group] = win(f"Microsoft.Network/networkInterfaces/nic-pe-textvideo-{group}")
        zones[group] = win(f"Microsoft.Network/privateDnsZones/{ZONES[group]}")
        links[group] = f"{zones[group]}/virtualNetworkLinks/link-{VNET}"
        zone_groups[group] = f"{endpoints[group]}/privateDnsZoneGroups/default"
    subnets = {"cae": f"{vnet}/subnets/snet-cae", "pe": f"{vnet}/subnets/snet-pe"}
    targets = {"blob": prot["storage"], "table": prot["storage"], "queue": prot["storage"],
               "vault": prot["vault"], "registry": prot["registry"]}
    data = {"container": f"{prot['storage']}/blobServices/default/containers/r4w-{run_id}",
            "table": f"{prot['storage']}/tableServices/default/tables/R4w{run_id}",
            "queue": f"{prot['storage']}/queueServices/default/queues/r4w-{run_id}"}
    scopes = {"blob": data["container"], "table": data["table"], "queue": data["queue"],
              "registry": prot["registry"]}
    grants = {}
    for key, (who, role, scope_key) in ASSIGNMENTS.items():
        grants[key] = {"id": f"{scopes[scope_key]}/providers/Microsoft.Authorization/roleAssignments/{names[key]}",
                       "who": who, "roleDefinition": role, "scope": scopes[scope_key]}
    apps = {"api": win(API_APP), "worker": win(WORKER_JOB)}
    probe = win(PROBE_JOB)
    whatif_network = sorted(list(top.values()) + list(endpoints.values()) + list(zones.values())
                            + list(links.values()) + list(zone_groups.values()))
    post_network = sorted(list(top.values()) + list(endpoints.values()) + list(nics.values())
                          + list(zones.values()))
    plan = {
        "planVersion": 4,
        "subscriptionId": sub,
        "runId": run_id,
        "windowEndUtc": window_end,
        "snapshotSha256": snap,
        "ownerIp": owner_ip,
        "windowGroup": _group_id(sub, WINDOW_GROUP),
        "platformGroup": _group_id(sub, PLATFORM_GROUP),
        "stopNewWorkUtc": (end - ROLLBACK_RESERVE).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "deployments": {
            name: f"{_group_id(sub, WINDOW_GROUP if name != 'roles' else SHARED_GROUP)}/providers/"
                  f"Microsoft.Resources/deployments/a18-{name}-{run_id}"
            for name in ("network", "roles", "api", "worker", "probe")},
        "vnetId": vnet,
        "top": top,
        "subnets": subnets,
        "assignmentNames": names,
        "endpoints": endpoints,
        "nics": nics,
        "endpointTargets": targets,
        "zones": zones,
        "links": links,
        "zoneGroups": zone_groups,
        "dataScopes": data,
        "apps": apps,
        "probeJob": probe,
        "images": images,
        "whatIfNetworkCreates": whatif_network,
        "postApplyWindow": {"network": post_network, "full": sorted(post_network + list(apps.values()))},
        "grants": grants,
        "protected": prot,
        "rollback": rollback,
        "forwardOrder": FORWARD_ORDER,
        "teardownOrder": TEARDOWN_ORDER,
    }
    _disjoint(plan)
    return plan


def _all_creates(plan):
    out = list(plan["postApplyWindow"]["full"]) + [plan["probeJob"]] + list(plan["links"].values()) \
        + list(plan["zoneGroups"].values()) + list(plan["subnets"].values()) \
        + list(plan["dataScopes"].values()) + [g["id"] for g in plan["grants"].values()]
    return {_k(x) for x in out}


def _disjoint(plan):
    keep = {_k(x) for x in list(plan["protected"].values()) + plan["rollback"]["oldJobs"]}
    overlap = _all_creates(plan) & keep
    if overlap:
        raise Refused(f"Planned create overlaps a protected or rollback ID: {sorted(overlap)[0]}")
    window = _k(plan["windowGroup"]) + "/"
    for rid in keep:
        if rid.startswith(window):
            raise Refused(f"Protected ID inside the window group: {rid}")


def _load_plan(plan):
    if not isinstance(plan, dict) or plan.get("planVersion") != 4:
        raise Refused("Not a version-4 A18 plan")
    inputs = {"snapshotSha256": plan.get("snapshotSha256"), "rollback": plan.get("rollback"),
              "images": plan.get("images"), "ownerIp": plan.get("ownerIp")}
    rebuilt = build_plan(plan.get("subscriptionId"), plan.get("windowEndUtc"), inputs, plan.get("runId"),
                         plan.get("assignmentNames"))
    if rebuilt != plan:
        raise Refused("Plan was edited after it was generated")
    return plan


# ---------------------------------------------------------------- pinned shapes (M6)
def _get(item, rid, kind, what=None):
    """ARM GET object bound to its exact expected ID and type; returns properties (M6)."""
    what = what or kind
    if not isinstance(item, dict) or not isinstance(item.get("properties"), dict):
        raise Refused(f"{what} is not an ARM GET object with nested properties")
    if _k(_check_id(item.get("id"), what)) != _k(rid):
        raise Refused(f"{what} body names another resource than {rid}")
    want = TYPES.get(kind, kind)
    if not isinstance(item.get("type"), str) or item["type"].lower() != want.lower():
        raise Refused(f"{what} body is not of type {want}")
    return item["properties"]


def _need(mapping, key, what):
    if not isinstance(mapping, dict) or key not in mapping:
        raise Refused(f"{what}: missing {key}")
    return mapping[key]


def _cap(capture, key):
    if not isinstance(capture, dict) or key not in capture:
        raise Refused(f"Capture lacks {key}")
    return capture[key]


def _owned_tags(tags, plan, what):
    tags = tags if isinstance(tags, dict) else {}
    if tags.get("release") != RELEASE_TAG or tags.get("windowEndUtc") != plan["windowEndUtc"] \
            or tags.get("a18Run") != plan["runId"]:
        raise Refused(f"{what} lacks this run's ownership tags")


def _readback(entry, what):
    """Exact-ID GET result: {"httpStatus": int, "errorCode": str|None, "body": object|None}."""
    if not isinstance(entry, dict) or set(entry) != {"httpStatus", "errorCode", "body"} \
            or not isinstance(entry["httpStatus"], int):
        raise Refused(f"{what}: read-back must be {{httpStatus, errorCode, body}}")
    return entry


def _by_id(mapping, what):
    if not isinstance(mapping, dict):
        raise Refused(f"{what} must be an object keyed by exact resource ID")
    out = {}
    for key, value in mapping.items():
        k = _k(_check_id(key, what))
        if k in out:
            raise Refused(f"{what} lists {k} twice")
        out[k] = value
    return out


ARM = "https://management.azure.com"
LIST_SEGMENT = {"subnets": "subnets", "links": "virtualNetworkLinks", "recordSets": "ALL",
                "zoneGroups": "privateDnsZoneGroups"}


def _bound_chain(pages, url, items, what):
    """Round-8 pre-review H-1: the chain describes THIS listing: page 1 is the exact unfiltered ARM list URL for
    the parent, and the pages' counts add up to the items captured."""
    _page_chain(pages, what)
    parsed = urllib.parse.urlsplit(pages[0]["requestUrl"])
    params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if f"{parsed.scheme}://{parsed.netloc}{urllib.parse.unquote(parsed.path)}".lower() != url.lower() or \
            parsed.fragment or [k for k, _ in params] != ["api-version"]:
        raise Refused(f"{what}: the first page read is not the unfiltered list URL {url} (R7-03, R8-03)")
    # R8-03: the inventory is what the verified pages held, by exact ID, not a count.
    seen = []
    for page in pages:
        ids = page.get("ids")
        if not isinstance(ids, list) or len(ids) != page["count"]:
            raise Refused(f"{what}: each page lists the exact IDs it returned (R8-03)")
        seen += [_k(str(x)) for x in ids]
    captured = sorted(_k(str((x or {}).get("id") or "")) for x in items) if isinstance(items, list) else None
    if len(seen) != len(set(seen)) or sorted(seen) != captured:
        raise Refused(f"{what}: the captured items are not exactly what the pages returned (R8-03)")


def _page_chain(pages, what):
    """R7-03 (Scott: the receipt shows the complete page chain): the runner's record of every page it read for a
    listing, in order: [{requestUrl, count, nextLink?}]. Each page's nextLink is the next page's requestUrl and the
    last page has none, so a truncated listing can't pass."""
    if not isinstance(pages, list) or not pages:
        raise Refused(f"{what}: no page chain")
    for n, page in enumerate(pages):
        if not isinstance(page, dict) or not isinstance(page.get("requestUrl"), str) or not page["requestUrl"] or \
                not isinstance(page.get("count"), int) or isinstance(page.get("count"), bool) or page["count"] < 0:
            raise Refused(f"{what}: page {n + 1} is not {{requestUrl, count, nextLink?}}")
        nxt = page.get("nextLink")
        base = urllib.parse.urlsplit(page["requestUrl"])
        first = urllib.parse.urlsplit(pages[0]["requestUrl"])
        if (base.scheme, base.netloc, urllib.parse.unquote(base.path).lower()) != \
                (first.scheme, first.netloc, urllib.parse.unquote(first.path).lower()) or \
                [p_["requestUrl"] for p_ in pages].count(page["requestUrl"]) != 1:
            raise Refused(f"{what}: page {n + 1} repeats a page or belongs to another listing (round 11)")
        if n + 1 < len(pages):
            if nxt != pages[n + 1].get("requestUrl"):
                raise Refused(f"{what}: page {n + 1}'s nextLink is not the next page read (R7-03)")
        elif nxt:
            raise Refused(f"{what}: the last page read still has a nextLink; the listing is truncated (R7-03)")
    return sum(p["count"] for p in pages)


def _list_by_id(items, what):
    """A list of ARM objects -> {id: item}; duplicates refuse BEFORE the map is built (M6)."""
    if not isinstance(items, list):
        raise Refused(f"{what} must be a list")
    out = {}
    for item in items:
        rid = _k(_check_id(item.get("id") if isinstance(item, dict) else None, what))
        if rid in out:
            raise Refused(f"{what} lists {rid} twice")
        out[rid] = item
    return out


def _receipt(plan, receipt, checks, what):
    """A consumed receipt: this run's PASS of one of `checks`. planSha256 is enforced by the CLI (M4)."""
    if isinstance(checks, str):
        checks = (checks,)
    if not isinstance(receipt, dict) or receipt.get("result") != "PASS" or receipt.get("check") not in checks \
            or receipt.get("runId") != plan["runId"]:
        raise Refused(f"{what} is not this run's {' or '.join(checks)} PASS")
    return receipt


def _request(plan, request, name, template_bytes, params_bytes, what):
    """R3-06: the request that produced a preview (or an apply), recorded by the runner: the pinned
    deployment name and group, Incremental mode, and the digests of the exact compiled template and
    parameter bytes. The checker re-hashes the bytes it is given and requires the same digests."""
    want = {"deploymentId": plan["deployments"][name], "mode": "Incremental",
            "templateSha256": hashlib.sha256(template_bytes).hexdigest(),
            "parametersSha256": hashlib.sha256(params_bytes).hexdigest()}
    if not isinstance(request, dict) or set(request) != set(want) or \
            _k(_check_id(request.get("deploymentId"), what)) != _k(want["deploymentId"]) or \
            {k: v for k, v in request.items() if k != "deploymentId"} != \
            {k: v for k, v in want.items() if k != "deploymentId"}:
        raise Refused(f"{what}: the request is not the pinned deployment, Incremental mode and these exact bytes")
    return dict(want)


def _before_stop(plan, at, what):
    """D74 / R3-11: forward work stops ROLLBACK_RESERVE before windowEndUtc."""
    if at >= _utc(plan["stopNewWorkUtc"], "stopNewWorkUtc"):
        raise Refused(f"{what} is after the stop-new-work time {plan['stopNewWorkUtc']} (D74)")


def _first(entries, kind, phase=None):
    return next((e for e in entries if e["kind"] == kind and (phase is None or e["phase"] == phase)), None)


def _bytes_match(receipt, template_bytes, params_bytes, what, apply_request=None, plan=None, name=None):
    """M1 / R3-06: the apply's exact template and parameter bytes, deployment, group and mode are the
    ones the preview was approved on."""
    if receipt.get("templateSha256") != hashlib.sha256(template_bytes).hexdigest() or \
            receipt.get("parametersSha256") != hashlib.sha256(params_bytes).hexdigest():
        raise Refused(f"{what}: the applied template or parameters differ from the approved preview")
    if plan is not None and _request(plan, apply_request, name, template_bytes, params_bytes, what) != \
            receipt.get("request"):
        raise Refused(f"{what}: the apply request differs from the approved preview's request")


# ---------------------------------------------------------------- preflight
def _old_job_inventory(plan, items):
    """M3: every job whose environment is the pinned old environment, from a complete listing."""
    found = set()
    for rid, item in _list_by_id(items, "job inventory").items():
        p = _get(item, rid, "job", "inventoried job")
        if _k(p.get("environmentId") or "") == _k(plan["protected"]["oldEnvironment"]):
            found.add(rid)
    return found


def preflight(plan, snapshot_bytes, capture):
    """Capture: groups, sharedInventory, absentReadback (11 outside creates), watchers,
    jobInventory (`az containerapp job list` across the subscription, full ARM objects).
    R3-04: the recovery snapshot and the image set are validated here, before the first mutation."""
    plan = _load_plan(plan)
    _snapshot(plan, snapshot_bytes)
    if set(plan["images"]) != {"api", "worker", "probe"}:
        raise Refused("The plan must carry approved api, worker and probe digests before the window opens")
    groups = {_k(_check_id(g.get("id") if isinstance(g, dict) else None, "group"))
              for g in _cap(capture, "groups")}
    for gid in (plan["windowGroup"], plan["platformGroup"]):
        if _k(gid) in groups:
            raise Refused(f"Group exists before the window opens: {gid}")
    shared = {_k(_check_id(x, "shared inventory")) for x in _cap(capture, "sharedInventory")}
    for name, rid in plan["protected"].items():
        if name != "sharedGroup" and _k(rid) not in shared:
            raise Refused(f"Protected resource not found before the window ({name}): {rid}")
    if _k(plan["protected"]["sharedGroup"]) not in groups:
        raise Refused("rg-textvideo-dev not found")
    for rid in plan["rollback"]["oldJobs"]:
        if _k(rid) not in shared:
            raise Refused(f"Rollback target not found before the window: {rid}")
    if _old_job_inventory(plan, _cap(capture, "jobInventory")) != {_k(j) for j in plan["rollback"]["oldJobs"]}:
        raise Refused("The plan's oldJobs differ from the complete job inventory of cae-textvideo-dev (M3)")
    absent = _by_id(_cap(capture, "absentReadback"), "absent read-back")
    outside = [plan["dataScopes"][k] for k in ("container", "table", "queue")] + \
        [g["id"] for g in plan["grants"].values()]
    if set(absent) != {_k(x) for x in outside}:
        raise Refused("Absent read-back must cover exactly the planned data scopes and grants")
    grant_ids = {_k(g["id"]) for g in plan["grants"].values()}
    codes = {}
    for rid in outside:
        entry = _readback(absent[_k(rid)], rid)
        allowed = GRANT_GONE if _k(rid) in grant_ids else NOT_FOUND
        if entry["httpStatus"] != 404 or entry["errorCode"] not in allowed:
            raise Refused(f"Planned outside create is not confirmed absent before the window: {rid}")
        codes[_k(rid)] = entry["errorCode"]
    watchers = sorted(_k(_check_id(w.get("id") if isinstance(w, dict) else None, "watcher"))
                      for w in _cap(capture, "watchers")
                      if isinstance(w, dict) and (w.get("location") or "").lower() == LOCATION)
    return {"result": "PASS", "check": "preflight", "notFoundCodes": codes, "watcherIds": watchers}


# ---------------------------------------------------------------- network shape (what-if and read-back)
def _rule(name, priority, access, protocol, source, dest, port):
    return {"name": name, "priority": priority, "direction": "Inbound", "access": access, "protocol": protocol,
            "sourceAddressPrefix": source, "sourcePortRange": "*", "destinationAddressPrefix": dest,
            "destinationPortRange": port}


def _env_nsg_rules(plan):
    return [_rule("allow-owner-https-ingress", 100, "Allow", "Tcp", f"{plan['ownerIp']}/32", CAE_PREFIX, "443"),
            _rule("allow-azure-load-balancer", 200, "Allow", "*", "AzureLoadBalancer", CAE_PREFIX, "*"),
            _rule("allow-environment-internal", 300, "Allow", "*", CAE_PREFIX, CAE_PREFIX, "*"),
            _rule("deny-other-vnet-inbound", 4000, "Deny", "*", "VirtualNetwork", "*", "*"),
            _rule("deny-all-other-inbound", 4090, "Deny", "*", "*", "*", "*")]


def _pe_nsg_rules():
    return [_rule("allow-vnet-to-endpoints", 100, "Allow", "Tcp", "VirtualNetwork", "VirtualNetwork", "443"),
            _rule("deny-all-other-inbound", 4000, "Deny", "*", "*", "*", "*")]


def _check_nsg(props, expected, what):
    """M1: the subnet NSG's custom rules are exactly the planned ones (a subnet control, not app ingress)."""
    rules = props.get("securityRules")
    if not isinstance(rules, list):
        raise Refused(f"{what} has no rule list")
    got = []
    for r in rules:
        r = r if isinstance(r, dict) else {}
        p = r.get("properties") or {}
        got.append({"name": r.get("name"), **{k: p.get(k) for k in expected[0] if k != "name"}})
    if sorted(got, key=lambda x: str(x["name"])) != sorted(expected, key=lambda x: x["name"]):
        raise Refused(f"{what} rules differ from the plan (owner /32 on 443, platform exceptions, explicit denies)")


def _check_subnets(plan, subnets, what):
    """M1: both subnets' prefix, delegation, NAT, NSG and endpoint network policy."""
    by_name = {}
    for s in subnets or []:
        s = s if isinstance(s, dict) else {}
        name = s.get("name") or (s.get("id") or "").rsplit("/", 1)[-1]
        if name in by_name:
            raise Refused(f"{what} lists subnet {name} twice")
        by_name[name] = s.get("properties") or {}
    if set(by_name) != {"snet-cae", "snet-pe"}:
        raise Refused(f"{what} subnets differ from snet-cae and snet-pe")
    cae, pe = by_name["snet-cae"], by_name["snet-pe"]
    delegations = [((d or {}).get("properties") or {}).get("serviceName") for d in cae.get("delegations") or []]
    if cae.get("addressPrefix") != CAE_PREFIX or delegations != ["Microsoft.App/environments"] \
            or _k(((cae.get("natGateway") or {}).get("id")) or "") != _k(plan["top"]["nat"]) \
            or _k(((cae.get("networkSecurityGroup") or {}).get("id")) or "") != _k(plan["top"]["environmentNsg"]):
        raise Refused(f"{what}: snet-cae differs (prefix, Container Apps delegation, NAT, NSG)")
    if pe.get("addressPrefix") != PE_PREFIX or pe.get("privateEndpointNetworkPolicies") != "Enabled" \
            or _k(((pe.get("networkSecurityGroup") or {}).get("id")) or "") != _k(plan["top"]["endpointNsg"]) \
            or pe.get("delegations") or pe.get("natGateway"):
        raise Refused(f"{what}: snet-pe differs (prefix, NSG, endpoint network policies)")


def _check_endpoint_props(plan, g, p, what, readback):
    conns = p.get("privateLinkServiceConnections") or []
    cp = (conns[0].get("properties") or {}) if len(conns) == 1 and isinstance(conns[0], dict) else {}
    if _k(cp.get("privateLinkServiceId") or "") != _k(plan["endpointTargets"][g]) or cp.get("groupIds") != [g]:
        raise Refused(f"{what}: endpoint {g} is not bound to its pinned target and subresource (R4-10)")
    if p.get("manualPrivateLinkServiceConnections"):
        raise Refused(f"{what}: endpoint {g} uses a manual connection (auto-approved connection required)")
    if _k(((p.get("subnet") or {}).get("id")) or "") != _k(plan["subnets"]["pe"]):
        raise Refused(f"{what}: endpoint {g} is not in snet-pe")
    if readback:
        if ((cp.get("privateLinkServiceConnectionState") or {}).get("status")) != "Approved":
            raise Refused(f"{what}: endpoint {g} connection is not Approved")
        if [_k((n or {}).get("id") or "") for n in p.get("networkInterfaces") or []] != [_k(plan["nics"][g])]:
            raise Refused(f"{what}: endpoint {g} does not use its planned NIC")
    elif p.get("customNetworkInterfaceName") != plan["nics"][g].rsplit("/", 1)[-1]:
        raise Refused(f"{what}: endpoint {g} previews another NIC name")


def _workspace_customer_id(plan, entry):
    """R4-07: the exact planned Log Analytics workspace, read by ID and type; its customerId."""
    p = _get(entry, plan["protected"]["logAnalytics"], "Microsoft.OperationalInsights/workspaces", "Log Analytics workspace")
    cid = p.get("customerId")
    if not isinstance(cid, str) or not GUID_RE.match(cid):
        raise Refused("The planned Log Analytics workspace has no customerId")
    return cid.lower()


def _check_logs(plan, p, workspace, what):
    logs = p.get("appLogsConfiguration") or {}
    cid = ((logs.get("logAnalyticsConfiguration") or {}).get("customerId") or "")
    if logs.get("destination") != "log-analytics" or not isinstance(cid, str) or \
            cid.lower() != _workspace_customer_id(plan, workspace):
        raise Refused(f"{what}: environment logs go to another workspace than the planned one (R4-07)")


def _check_environment(plan, p, what):
    vc = p.get("vnetConfiguration") or {}
    if _k(vc.get("infrastructureSubnetId") or "") != _k(plan["subnets"]["cae"]) or vc.get("internal") is not False \
            or p.get("infrastructureResourceGroup") != PLATFORM_GROUP:
        raise Refused(f"{what}: environment is not in snet-cae, external, with the planned platform group")


# ---------------------------------------------------------------- what-if
def _changes(whatif, what):
    if not isinstance(whatif, dict) or whatif.get("status") != "Succeeded":
        raise Refused(f"{what} what-if did not succeed")
    changes = whatif.get("changes")
    if not isinstance(changes, list):
        raise Refused(f"{what} what-if has no change list")
    seen, out = set(), []
    for c in changes:
        c = c if isinstance(c, dict) else {}
        rid = _k(_check_id(c.get("resourceId"), f"{what} change"))
        if rid in seen:
            raise Refused(f"{what} what-if lists {rid} twice")
        seen.add(rid)
        out.append((c.get("changeType"), rid, c.get("after")))
    return out


def check_whatif_network(plan, whatif, template_bytes, params_bytes):
    plan = _load_plan(plan)
    request = _request(plan, whatif.get("request") if isinstance(whatif, dict) else None, "network",
                       template_bytes, params_bytes, "Network what-if")
    window = _k(plan["windowGroup"]) + "/"
    afters = {}
    for change, rid, after in _changes(whatif, "network"):
        if change != "Create":
            raise Refused(f"Network what-if: {change} on {rid} (only Create of planned IDs is allowed)")
        if not rid.startswith(window):
            raise Refused(f"Network what-if creates outside the window group: {rid}")
        afters[rid] = after if isinstance(after, dict) else {}
    expected = {_k(x) for x in plan["whatIfNetworkCreates"]}
    if set(afters) != expected:
        missing, extra = sorted(expected - set(afters)), sorted(set(afters) - expected)
        raise Refused(f"Network what-if differs from the plan: missing {missing[:1]}, unplanned {extra[:1]}")
    for rid, after in afters.items():
        if "/privatednszonegroups/" in rid:
            continue  # zone groups carry no tags; their target zone is checked below
        _owned_tags(after.get("tags"), plan, f"what-if {rid}")

    def props(rid):
        return _need(afters[_k(rid)], "properties", f"what-if {rid}") or {}
    for g in ENDPOINT_GROUPS:
        _check_endpoint_props(plan, g, props(plan["endpoints"][g]), "Network what-if", readback=False)
        link = props(plan["links"][g])
        if _k(((link.get("virtualNetwork") or {}).get("id")) or "") != _k(plan["vnetId"]) \
                or link.get("registrationEnabled") is not False:
            raise Refused(f"Link {g} previews another VNet or auto-registration")
        configs = props(plan["zoneGroups"][g]).get("privateDnsZoneConfigs") or []
        if [_k(((c or {}).get("properties") or {}).get("privateDnsZoneId") or "") for c in configs] != \
                [_k(plan["zones"][g])]:
            raise Refused(f"Zone group {g} previews another zone than its own (M1)")
    vnet = props(plan["vnetId"])
    if (vnet.get("addressSpace") or {}).get("addressPrefixes") != [ADDRESS_SPACE]:
        raise Refused("VNet previews another address space")
    _check_subnets(plan, vnet.get("subnets"), "Network what-if")
    _check_nsg(props(plan["top"]["environmentNsg"]), _env_nsg_rules(plan), "Environment NSG preview")
    _check_nsg(props(plan["top"]["endpointNsg"]), _pe_nsg_rules(), "Endpoint NSG preview")
    env = props(plan["top"]["environment"])
    _check_environment(plan, env, "Network what-if")
    # R3-06: region, the Consumption-only profile, the log destination, the NAT gateway's one IP.
    for rid, after in afters.items():
        regional = "/privatednszones/" not in rid
        if regional and "/privatednszonegroups/" not in rid and after.get("location") != LOCATION:
            raise Refused(f"what-if {rid} previews another region than {LOCATION}")
        if not regional and "/privatednszonegroups/" not in rid and after.get("location") != "global":
            raise Refused(f"what-if {rid} previews a private DNS zone or link outside the global location")
    if env.get("workloadProfiles") != [{"name": "Consumption", "workloadProfileType": "Consumption"}]:
        raise Refused("Environment previews another workload profile")
    _check_logs(plan, env, _cap(whatif, "logAnalytics"), "network what-if")
    nat, nat_ip = afters[_k(plan["top"]["nat"])], afters[_k(plan["top"]["natIp"])]
    if [_k((i or {}).get("id") or "") for i in (nat.get("properties") or {}).get("publicIpAddresses") or []] != \
            [_k(plan["top"]["natIp"])] or (nat.get("sku") or {}).get("name") != "Standard" or \
            (nat_ip.get("sku") or {}).get("name") != "Standard" or \
            (nat_ip.get("properties") or {}).get("publicIPAllocationMethod") != "Static":
        raise Refused("NAT gateway or its IP previews another configuration than one Standard static IP")
    return {"result": "PASS", "check": "what-if network", "creates": len(afters), "request": request,
            "templateSha256": request["templateSha256"], "parametersSha256": request["parametersSha256"]}


def check_whatif_roles(plan, network_receipt, whatif, template_bytes, params_bytes):
    """H1/M1: the roles preview consumes the network PASS; principals come from its exact identity GETs."""
    plan = _load_plan(plan)
    principals, _ = _persisted(plan, _receipt(plan, network_receipt, "verify-network", "Network receipt"))
    request = _request(plan, whatif.get("request") if isinstance(whatif, dict) else None, "roles",
                       template_bytes, params_bytes, "Roles what-if")
    grants = {_k(g["id"]): g for g in plan["grants"].values()}
    data = {_k(v): k for k, v in plan["dataScopes"].items()}
    creates = {}
    for change, rid, after in _changes(whatif, "roles"):
        if change in ("Ignore", "NoChange") and rid not in grants and rid not in data:
            continue  # unrelated existing resources in rg-textvideo-dev, untouched
        if change != "Create":
            raise Refused(f"Roles what-if: {change} on {rid}")
        creates[rid] = after if isinstance(after, dict) else {}
    if set(creates) != set(grants) | set(data):
        missing = sorted((set(grants) | set(data)) - set(creates))
        extra = sorted(set(creates) - set(grants) - set(data))
        raise Refused(f"Roles what-if differs from the plan: missing {missing[:1]}, unplanned {extra[:1]}")
    for rid, grant in grants.items():
        p = creates[rid].get("properties") or {}
        if (p.get("principalId") or "").lower() != principals[grant["who"]] \
                or not (p.get("roleDefinitionId") or "").lower().endswith("/" + grant["roleDefinition"]) \
                or p.get("principalType") != "ServicePrincipal" \
                or p.get("condition") or plan["runId"] not in (p.get("description") or ""):
            raise Refused(f"Roles what-if grant differs from its plan: {rid}")
        for scope in (p.get("scope"), creates[rid].get("scope")):  # R3-06: any returned scope must agree
            if scope is not None and _k(scope) != _k(grant["scope"]):
                raise Refused(f"Roles what-if grant names another scope than its ID: {rid}")
    for rid, kind in data.items():
        p = creates[rid].get("properties") or {}
        if kind in ("container", "queue"):
            _owned_tags(p.get("metadata"), plan, f"Roles what-if {kind} metadata (R4-03: full marker)")
        if kind == "container" and p.get("publicAccess") != "None":
            raise Refused("Roles what-if container is not publicAccess None (M1)")
    return {"result": "PASS", "check": "what-if roles", "creates": len(creates), "principals": principals,
            "request": request, "templateSha256": request["templateSha256"],
            "parametersSha256": request["parametersSha256"]}


# ---------------------------------------------------------------- identities (M5)
def _window_identities(plan, capture, group_absent, require_owned):
    """Exact-ID GETs of the two planned identities (never deployment outputs).
    Returns {who: {"principal", "clientId", "state": owned|absent|unknown}}.
    A ResourceGroupNotFound read is absent only when the group itself reads back absent (M5)."""
    reads = _by_id(_cap(capture, "identities"), "identity read-back")
    want = {"api": plan["top"]["apiIdentity"], "worker": plan["top"]["workerIdentity"]}
    if set(reads) != {_k(v) for v in want.values()}:
        raise Refused("Identity read-back must cover exactly the two planned window identities")
    out = {}
    for who, rid in want.items():
        entry = _readback(reads[_k(rid)], rid)
        state = {"principal": None, "clientId": None, "state": "unknown"}
        if entry["httpStatus"] == 404 and (entry["errorCode"] == "ResourceNotFound" or
                                           (entry["errorCode"] == "ResourceGroupNotFound" and group_absent)):
            state["state"] = "absent"
        elif entry["httpStatus"] == 200:
            try:
                p = _get(entry["body"], rid, "identity", f"identity {who}")
                _owned_tags(entry["body"].get("tags"), plan, f"identity {who}")
                pid, cid = (p.get("principalId") or "").lower(), (p.get("clientId") or "").lower()
                if GUID_RE.match(pid) and GUID_RE.match(cid):
                    state = {"principal": pid, "clientId": cid, "state": "owned"}
            except Refused:
                pass
        if require_owned and state["state"] != "owned":
            raise Refused(f"Window identity {who} is not owned by this run or its state is unknown")
        out[who] = state
    if out["api"]["principal"] and out["api"]["principal"] == out["worker"]["principal"]:
        raise Refused("Window identities share a principal ID")
    return out


def _persisted(plan, receipt):
    principals, clients = receipt.get("principals") or {}, receipt.get("clientIds") or {}
    if set(principals) != {"api", "worker"} or set(clients) != {"api", "worker"} or \
            not all(isinstance(v, str) and GUID_RE.match(v) for v in list(principals.values()) + list(clients.values())):
        raise Refused("Receipt lacks the persisted window principals and client IDs")
    return principals, clients


# ---------------------------------------------------------------- children, per parent (H2)
CHILD_KEYS = {"vnet": ("subnets",), "zone": ("links", "recordSets"), "endpoint": ("zoneGroups",)}


def _parents(plan):
    out = {_k(plan["vnetId"]): ("vnet", None)}
    for g in ENDPOINT_GROUPS:
        out[_k(plan["zones"][g])] = ("zone", g)
        out[_k(plan["endpoints"][g])] = ("endpoint", g)
    return out


def _check_child(plan, key, g, rid, item):
    if key == "subnets":
        _get(item, rid, "subnet")
    elif key == "links":
        p = _get(item, rid, "link")
        if _k(((p.get("virtualNetwork") or {}).get("id")) or "") != _k(plan["vnetId"]) \
                or p.get("registrationEnabled") is not False:
            raise Refused(f"Zone link not bound to this window's VNet only: {rid}")
        _owned_tags(item.get("tags"), plan, rid)
    else:
        p = _get(item, rid, "zoneGroup")
        configs = p.get("privateDnsZoneConfigs") or []
        if [_k(((c or {}).get("properties") or {}).get("privateDnsZoneId") or "") for c in configs] != \
                [_k(plan["zones"][g])]:
            raise Refused(f"Zone group for {g} does not point at its planned zone only")


def _check_record(plan, g, rid, item):
    zone = _k(plan["zones"][g])
    if rid == f"{zone}/soa/@":
        _get(item, rid, "recordSOA")
        return
    if not rid.startswith(f"{zone}/a/") or rid.rsplit("/", 1)[-1] not in {n.lower() for n in RECORD_NAMES[g]}:
        raise Refused(f"Unexpected record set in {ZONES[g]}: {rid}")
    _get(item, rid, "recordA")


def _children(plan, children, group_absent, strict):
    """Children read through each parent's provider API (H2: completeness per parent).

    children = {"parents": {parentId: read-back}, "subnets": {vnetId: [...]},
                "links": {zoneId: [...]}, "recordSets": {zoneId: [...]}, "zoneGroups": {endpointId: [...]}}.
    strict (verify stages): every parent present and owned, every planned child present.
    Otherwise (teardown): a present parent without its complete child listing, or a child list
    under an absent parent, is unknown. Returns (records, unknown, present parents)."""
    if not isinstance(children, dict) or set(children) != {"parents", "subnets", "links", "recordSets",
                                                            "zoneGroups"}:
        raise Refused("children must hold exactly parents, subnets, links, recordSets and zoneGroups")
    parents = _by_id(children["parents"], "child parents")
    lists = {key: _by_id(children[key], key) for key in ("subnets", "links", "recordSets", "zoneGroups")}
    planned = _parents(plan)
    if set(parents) != set(planned):
        raise Refused("Parent read-backs must cover exactly the VNet, the five zones and the five endpoints")
    for key, per in lists.items():
        stray = set(per) - {p for p, (kind, _) in planned.items() if key in CHILD_KEYS[kind]}
        if stray:
            raise Refused(f"{key} listed under a parent that cannot hold them: {sorted(stray)[0]}")
    want = {"subnets": {_k(x) for x in plan["subnets"].values()},
            "links": {_k(x) for x in plan["links"].values()},
            "zoneGroups": {_k(x) for x in plan["zoneGroups"].values()}}
    unknown, records, present, found_all = [], {}, set(), set()
    for prid, (kind, g) in planned.items():
        entry = _readback(parents[prid], prid)
        if entry["httpStatus"] == 404 and (entry["errorCode"] == "ResourceNotFound" or
                                           (entry["errorCode"] == "ResourceGroupNotFound" and group_absent)):
            if strict:
                raise Refused(f"Parent {prid} is absent")
            if any(lists[key].get(prid) for key in CHILD_KEYS[kind]):
                unknown.append(f"children listed under an absent parent: {prid}")
            continue
        try:
            if entry["httpStatus"] != 200:
                raise Refused(f"parent state unknown: {prid}")
            _get(entry["body"], prid, kind, f"parent {prid}")
            _owned_tags(entry["body"].get("tags"), plan, prid)
        except Refused as exc:
            if strict:
                raise
            unknown.append(f"parent not owned or unknown: {prid} ({exc})")
            continue
        present.add(prid)
        for key in CHILD_KEYS[kind]:
            try:
                if prid not in lists[key]:
                    raise Refused(f"no complete {key} listing for present parent {prid}")
                found = _list_by_id(lists[key][prid], f"{key} of {prid}")
                found_all |= set(found)
                if kind == "vnet":  # R4-03: the VNet's own subnet list and the child listing agree
                    embedded = (entry["body"].get("properties") or {}).get("subnets")
                    if not isinstance(embedded, list) or \
                            {_k(str((s or {}).get("id") or "")) for s in embedded} != set(found):
                        raise Refused(f"the VNet GET and its subnet listing disagree: {prid} (R4-03)")
                for rid, item in found.items():
                    if not rid.startswith(prid + "/"):
                        raise Refused(f"{key} item {rid} is not a child of {prid}")
                    if key == "recordSets":
                        _check_record(plan, g, rid, item)
                        records[rid] = item
                    elif rid not in want[key]:
                        raise Refused(f"unplanned {key[:-1]}: {rid}")
                    else:
                        _check_child(plan, key, g, rid, item)
                if strict and key != "recordSets" and set(found) != {r for r in want[key] if r.startswith(prid + "/")}:
                    raise Refused(f"{key} of {prid} differ from the plan")
                if strict and key == "recordSets" and \
                        {r.rsplit("/", 1)[-1] for r in found if "/a/" in r} != {n.lower() for n in RECORD_NAMES[g]}:
                    raise Refused(f"A records of {ZONES[g]} differ from the planned host names")
            except Refused as exc:
                if strict:
                    raise
                unknown.append(str(exc))
    return records, unknown, present, found_all


def _cross_check_records(binding, records):
    """Every planned A record must point at its endpoint NIC only."""
    for rid, record in records.items():
        if "/a/" not in rid:
            continue
        addrs = [(a or {}).get("ipv4Address") for a in ((record.get("properties") or {}).get("aRecords") or [])]
        name = rid.rsplit("/", 1)[-1]
        zone = rid.split("/privatednszones/")[1].split("/")[0]
        fqdn = f"{name}.{zone.replace('privatelink.', '', 1)}"
        if fqdn.endswith(".vaultcore.azure.net"):
            fqdn = fqdn.replace(".vaultcore.azure.net", ".vault.azure.net")
        want = (binding.get(fqdn) or {}).get("ip")
        if addrs != [want]:
            raise Refused(f"A record {rid} does not point at its endpoint NIC only")


# ---------------------------------------------------------------- post-apply pieces
def _connections(plan, by_target):
    by_target = _by_id(by_target, "endpoint connections")
    target_types = {_k(plan["protected"]["storage"]): "Microsoft.Storage/storageAccounts",
                    _k(plan["protected"]["vault"]): "Microsoft.KeyVault/vaults",
                    _k(plan["protected"]["registry"]): "Microsoft.ContainerRegistry/registries"}
    if set(by_target) != set(target_types):
        raise Refused("Endpoint connections must be read from exactly storage, vault and registry")
    out = []
    for target, listed in by_target.items():
        for rid, item in _list_by_id(listed, f"connections of {target}").items():
            if not rid.startswith(target + "/privateendpointconnections/"):
                raise Refused(f"Connection listed under the wrong target: {rid}")
            p = _get(item, rid, f"{target_types[target]}/privateEndpointConnections", "endpoint connection")
            pe = _need(p, "privateEndpoint", rid)
            pe_id = _k(_check_id((pe or {}).get("id"), f"{rid} privateEndpoint"))
            state = ((p.get("privateLinkServiceConnectionState") or {}).get("status")) or ""
            out.append((target, pe_id, state))
    return out


def _verify_connections(plan, by_target, expect_window, kept=None):
    window = _k(plan["windowGroup"]) + "/"
    mine = [(t, pe, s) for t, pe, s in _connections(plan, by_target) if pe.startswith(window)]
    if not expect_window:
        if mine:
            raise Refused(f"A target still has a connection from the window: {mine[0][1]}")
        return
    # Pre-review H2: with `kept`, expect exactly the endpoints teardown-ready kept (none when it kept none).
    expected = {(_k(plan["endpointTargets"][g]), _k(plan["endpoints"][g])) for g in ENDPOINT_GROUPS
                if kept is None or _k(plan["endpoints"][g]) in kept}
    if {(t, pe) for t, pe, _ in mine} != expected or len(mine) != len(expected) \
            or any(s != "Approved" for _, _, s in mine):
        raise Refused("Private endpoint connections on the targets differ from the plan")


def _verify_endpoints(plan, endpoints, nics):
    endpoints = _by_id(endpoints, "endpoints")
    nics = _by_id(nics, "nics")
    if set(endpoints) != {_k(x) for x in plan["endpoints"].values()} or \
            set(nics) != {_k(x) for x in plan["nics"].values()}:
        raise Refused("Endpoint and NIC read-backs must cover exactly the planned five each")
    binding = {}
    for g in ENDPOINT_GROUPS:
        item = endpoints[_k(plan["endpoints"][g])]
        p = _get(item, plan["endpoints"][g], "endpoint", f"endpoint {g}")
        _check_endpoint_props(plan, g, p, "Read-back", readback=True)
        _owned_tags(item.get("tags"), plan, f"endpoint {g}")
        nic = _get(nics[_k(plan["nics"][g])], plan["nics"][g], "nic", f"NIC {g}")
        if _k(((nic.get("privateEndpoint") or {}).get("id")) or "") != _k(plan["endpoints"][g]):
            raise Refused(f"NIC {g} does not belong to its planned endpoint")
        ips, dns = [], {}
        for cfg in nic.get("ipConfigurations") or []:
            cp = (cfg or {}).get("properties") or {}
            ip = cp.get("privateIPAddress")
            try:
                if ipaddress.ip_address(ip) not in ENDPOINT_SUBNET:
                    raise ValueError
            except (TypeError, ValueError):
                raise Refused(f"NIC {g} has an address outside snet-pe") from None
            ips.append(ip)
            # DNS is bound from the NIC itself; the endpoint's customDnsConfigs is never the source of truth.
            for fqdn in ((cp.get("privateLinkConnectionProperties") or {}).get("fqdns") or []):
                dns.setdefault(fqdn.lower(), []).append(ip)
        for fqdn in FQDNS[g]:
            addresses = dns.get(fqdn)
            if not addresses or len(addresses) != 1 or addresses[0] not in ips:
                raise Refused(f"{fqdn} is not bound to exactly one address on NIC {g}")
            binding[fqdn] = {"ip": addresses[0], "nic": plan["nics"][g], "dependency": g}
    return binding


def _env(container, what):
    env = {}
    for item in container.get("env") or []:
        item = item if isinstance(item, dict) else {}
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise Refused(f"{what} has an environment row without a name")
        if name in env:
            raise Refused(f"{what} sets {name} twice")
        if "secretRef" in item:
            raise Refused(f"{what} takes {name} from a secret (no secrets in the window, H4)")
        env[name] = item.get("value")
    return env


# Exact process each window workload may run (pre-review round 3, item 4). None = the image entrypoint.
COMMANDS = {"api": (None, None), "worker": (["python"], ["synthetic_worker_cli.py", "--once"]),
            "probe": (None, None)}


def _verify_runtime(plan, item, rid, kind, who, identities, client_id):
    """H4, every window workload: identity type and exact identities, registry pull by a window identity,
    no secrets, no init containers, volumes or sidecars, the pinned process, provisioning, environment,
    digest, client ID, data scopes, paid switches, provider."""
    p = _get(item, rid, kind, f"{who} app")
    _owned_tags(item.get("tags"), plan, f"{who} app")
    ident = item.get("identity") or {}
    if ident.get("type") != "UserAssigned":
        raise Refused(f"{who} identity type is not UserAssigned only")
    if {_k(x) for x in (ident.get("userAssignedIdentities") or {})} != {_k(x) for x in identities}:
        raise Refused(f"{who} does not run as exactly its window identities")
    if p.get("provisioningState") != "Succeeded":
        raise Refused(f"{who} is not provisioned")
    if _k(p.get("environmentId") or p.get("managedEnvironmentId") or "") != _k(plan["top"]["environment"]):
        raise Refused(f"{who} is not in cae-textvideo-priv")
    if item.get("location") != LOCATION or p.get("workloadProfileName") not in (None, "Consumption"):
        raise Refused(f"{who} is placed in another region or workload profile (R4-07)")
    config = p.get("configuration") or {}
    if config.get("secrets"):
        raise Refused(f"{who} has secrets configured (H4)")
    registries = config.get("registries") or []
    if len(registries) != 1 or not isinstance(registries[0], dict) or set(registries[0]) - {"server", "identity"} \
            or registries[0].get("server") != REGISTRY_SERVER \
            or _k(registries[0].get("identity") or "") not in {_k(x) for x in identities}:
        raise Refused(f"{who} does not pull from the pinned registry with a window identity only")
    template = p.get("template") or {}
    if template.get("initContainers") or template.get("volumes"):
        raise Refused(f"{who} has init containers or volumes (only the approved container may run)")
    containers = template.get("containers") or []
    if len(containers) != 1 or not isinstance(containers[0], dict) or containers[0].get("image") != plan["images"].get(who):
        raise Refused(f"{who} image is not the approved digest")
    if containers[0].get("volumeMounts"):
        raise Refused(f"{who} mounts a volume")
    command, args = COMMANDS[who]
    if (containers[0].get("command") or None) != command or (containers[0].get("args") or None) != args:
        raise Refused(f"{who} runs another process than the approved one")
    env = _env(containers[0], who)
    if client_id is not None and env.get("AZURE_CLIENT_ID") != client_id:
        raise Refused(f"{who} AZURE_CLIENT_ID is not its window identity's client ID (H4)")
    data = plan["dataScopes"]
    want = {"AZURE_STORAGE_ACCOUNT": STORAGE, "AZURE_BLOB_CONTAINER": data["container"].rsplit("/", 1)[1],
            "AZURE_JOBS_TABLE": data["table"].rsplit("/", 1)[1],
            "AZURE_SYNTHETIC_JOBS_QUEUE": data["queue"].rsplit("/", 1)[1]}
    for name, value in want.items():
        if env.get(name) != value:
            raise Refused(f"{who} {name} is not the window data scope")
    for name in PAID_SWITCHES:
        if env.get(name, "false") != "false":
            raise Refused(f"{who} has {name} on")
    for name in ("VIDEO_PROVIDER", "VIDEO_RENDER_PROVIDER"):
        if env.get(name, "disabled") != "disabled":
            raise Refused(f"{who} has a provider configured")
    for name in FORBIDDEN_ENV:
        if name in env:
            raise Refused(f"{who} carries {name}")
    return p, config, env


def _verify_api(plan, item, revision, client_id):
    """H4 / D11: active revision identical to the app, allow-only owner /32 ingress on one port, Entra
    settings, one CORS origin."""
    p, config, env = _verify_runtime(plan, item, plan["apps"]["api"], "containerApp", "api",
                                     [plan["top"]["apiIdentity"]], client_id)
    if config.get("activeRevisionsMode") != "Single":
        raise Refused("api is not in single-revision mode")
    ready = p.get("latestReadyRevisionName")
    if not isinstance(ready, str) or not ready or p.get("latestRevisionName") != ready:
        raise Refused("api's latest revision is not the ready, active one")
    rp = _get(revision, f"{plan['apps']['api']}/revisions/{ready}", "revision", "api active revision")
    rt = rp.get("template") or {}
    if rp.get("active") is not True or rp.get("trafficWeight") != 100 \
            or rt.get("containers") != (p.get("template") or {}).get("containers") \
            or rt.get("initContainers") or rt.get("volumes"):
        raise Refused("api's active revision is not the approved container (image, process and env) with all traffic")
    ingress = config.get("ingress") or {}
    rules = ingress.get("ipSecurityRestrictions") or []
    if ingress.get("external") is not True or ingress.get("allowInsecure") is not False \
            or ingress.get("targetPort") != 8000 or ingress.get("additionalPortMappings") \
            or ingress.get("exposedPort") not in (None, 0):
        raise Refused("api ingress is not external HTTPS-only on 8000 with no other port")
    if len(rules) != 1 or not isinstance(rules[0], dict) or rules[0].get("action") != "Allow" \
            or rules[0].get("ipAddressRange") != f"{plan['ownerIp']}/32":
        raise Refused("api ingress is not allow-only for the owner's /32 (D11)")
    if str(ingress.get("transport") or "").lower() != "auto":
        raise Refused("api ingress transport is not the template's auto (HTTP) transport (R3-07)")
    cors = ingress.get("corsPolicy") or {}
    if cors.get("allowedOrigins") != [STUDIO_ORIGIN] or cors.get("allowCredentials") is not False or \
            cors.get("allowedMethods") != ["GET", "POST", "PUT"] or \
            cors.get("allowedHeaders") != ["Authorization", "Content-Type"] or cors.get("maxAge") != 600:
        raise Refused("api CORS is not exactly the template's one origin, methods and headers (R3-07)")
    scale = (p.get("template") or {}).get("scale") or {}
    if scale.get("minReplicas") != 0 or scale.get("maxReplicas") != 1:
        raise Refused("api scale is not 0 to 1 replica (R3-07)")
    fqdn = ingress.get("fqdn")
    if not isinstance(fqdn, str) or not re.fullmatch(r"ca-textvideo-api-priv\.[a-z0-9-]+\.eastus\.azurecontainerapps\.io",
                                                     fqdn):
        raise Refused("api ingress FQDN is not the window app's")
    for name, value in ENTRA_ENV.items():
        if env.get(name) != value:
            raise Refused(f"api {name} is not the Entra / journey setting (D11)")
    return fqdn


def _verify_job(plan, item, who, identities, client_id):
    rid = plan["apps"]["worker"] if who == "worker" else plan["probeJob"]
    _, config, _ = _verify_runtime(plan, item, rid, "job", who, identities, client_id)
    manual = config.get("manualTriggerConfig") or {}
    if config.get("replicaTimeout") != 1200:
        raise Refused(f"Window {who} replica timeout is not the template's 1200 s (R3-07)")
    if config.get("triggerType") != "Manual" or config.get("replicaRetryLimit") != 0 \
            or config.get("scheduleTriggerConfig") or config.get("eventTriggerConfig") \
            or manual.get("parallelism") != 1 or manual.get("replicaCompletionCount") != 1:
        raise Refused(f"Window {who} is not one manual execution at a time without retries")


def _grant_marker(plan, grant):
    """Round 10 (R9-01): the exact description roles-private.bicep writes: 'R4 A18 run <runId> <key>'."""
    key = next(k for k, g in plan["grants"].items() if g is grant or _k(g["id"]) == _k(grant["id"]))
    return f"R4 A18 run {plan['runId']} {key}"


def _grant_owned(plan, grant, item, principals):
    """H2: exact principal, role, scope, no condition, this run in the description; body bound (M6)."""
    p = _get(item, grant["id"], "grant", "role assignment")
    role = (p.get("roleDefinitionId") or "").rstrip("/").split("/")[-1].lower()
    principal = principals.get(grant["who"])
    return bool(principal) and role == grant["roleDefinition"] and _k(p.get("scope") or "") == _k(grant["scope"]) \
        and (p.get("principalId") or "").lower() == principal \
        and not p.get("condition") and p.get("description") == _grant_marker(plan, grant)


def _inventory(items, principal, what):
    if not isinstance(items, list):
        raise Refused(f"{what} must be a list")
    out = set()
    for item in items:  # `az role assignment list --assignee-object-id ... --all` (flattened CLI shape)
        if not isinstance(item, dict) or (item.get("principalId") or "").lower() != principal:
            raise Refused(f"{what} contains another principal's assignment or a malformed row")
        out.add(_k(_check_id(item.get("id"), what)))
    if len(out) != len(items):
        raise Refused(f"{what} lists an assignment twice")
    return out


def _resources_equal(plan, listed, stage):
    expected = {_k(x) for x in plan["postApplyWindow"][stage]}
    optional = {_k(x) for x in plan["links"].values()}
    if stage == "full":
        expected = expected | {_k(plan["probeJob"])}  # pre-review item 5: the probe is verified, not tolerated
    core = {r for r in listed if r not in optional}
    if core != expected:
        missing, extra = sorted(expected - core), sorted(core - expected)
        raise Refused(f"Window group differs from the plan: missing {missing[:1]}, unplanned {extra[:1]}")
    for rid, item in listed.items():
        if "/networkinterfaces/" not in rid:
            _owned_tags(item.get("tags"), plan, rid)


def _network(plan, capture, stage, persisted=None):
    """Everything the network template created, read back by exact ID (shared by verify-network and
    verify-full). Returns (identities, dnsBinding, resource count)."""
    group = _cap(capture, "windowGroup")
    _get(group, plan["windowGroup"], "group", "window group")
    if (group.get("location") or "").lower() != LOCATION:
        raise Refused("Window group read-back is not in eastus")
    _owned_tags(group.get("tags"), plan, "window group")
    ids = _window_identities(plan, capture, group_absent=False, require_owned=True)
    if persisted is not None and ({w: ids[w]["principal"] for w in ids}, {w: ids[w]["clientId"] for w in ids}) \
            != persisted:
        raise Refused("Window identities changed since their principals were persisted")
    listed = _list_by_id(_cap(capture, "groupResources"), "window resources")
    _resources_equal(plan, listed, stage)
    records, _, _, _ = _children(plan, _cap(capture, "children"), group_absent=False, strict=True)
    vnet = _get(_cap(capture, "vnet"), plan["vnetId"], "vnet", "VNet")
    if (vnet.get("addressSpace") or {}).get("addressPrefixes") != [ADDRESS_SPACE]:
        raise Refused("VNet address space differs from the plan")
    _check_subnets(plan, vnet.get("subnets"), "VNet read-back")
    nsgs = _by_id(_cap(capture, "nsgs"), "NSG read-backs")
    if set(nsgs) != {_k(plan["top"]["environmentNsg"]), _k(plan["top"]["endpointNsg"])}:
        raise Refused("NSG read-backs must cover exactly the two planned NSGs")
    _check_nsg(_get(nsgs[_k(plan["top"]["environmentNsg"])], plan["top"]["environmentNsg"], "nsg"),
               _env_nsg_rules(plan), "Environment NSG")
    _check_nsg(_get(nsgs[_k(plan["top"]["endpointNsg"])], plan["top"]["endpointNsg"], "nsg"),
               _pe_nsg_rules(), "Endpoint NSG")
    _check_logs(plan, _get(_cap(capture, "environment"), plan["top"]["environment"], "environment"),
                _cap(capture, "logAnalytics"), "network read-back")
    _check_environment(plan, _get(_cap(capture, "environment"), plan["top"]["environment"], "environment"),
                       "Environment read-back")
    binding = _verify_endpoints(plan, _cap(capture, "endpoints"), _cap(capture, "nics"))
    _cross_check_records(binding, records)
    _verify_connections(plan, _cap(capture, "connections"), expect_window=True)
    return ids, binding, len(listed)


def _effective_equal(plan, capture, principals):
    effective = _cap(capture, "effective")
    for who in ("api", "worker"):
        want = {_k(g["id"]) for g in plan["grants"].values() if g["who"] == who}
        got = _inventory(_need(effective, who, "effective"), principals[who], f"effective {who}")
        if got != want:
            raise Refused(f"Effective roles for {who} differ from the plan: extra {sorted(got - want)[:1]}, "
                          f"missing {sorted(want - got)[:1]}")


def _grants_match(plan, capture, principals):
    grants = _by_id(_cap(capture, "grants"), "grant read-back")
    if set(grants) != {_k(g["id"]) for g in plan["grants"].values()}:
        raise Refused("Grant read-backs must cover exactly the planned exact IDs")
    for g in plan["grants"].values():
        if not _grant_owned(plan, g, grants[_k(g["id"])], principals):
            raise Refused(f"Role assignment does not match its plan: {g['id']}")


def verify_network(plan, whatif_receipt, template_bytes, params_bytes, capture):
    """H1 stage 1. Capture: windowGroup, identities, groupResources, children, vnet, nsgs, environment,
    endpoints, nics, connections, grantReadback (8 x 404), principalInventory (both EMPTY)."""
    plan = _load_plan(plan)
    _bytes_match(_receipt(plan, whatif_receipt, "what-if network", "Network what-if receipt"),
                 template_bytes, params_bytes, "Network apply", _cap(capture, "applyRequest"), plan, "network")
    ids, binding, count = _network(plan, capture, "network")
    reads = _by_id(_cap(capture, "grantReadback"), "grant read-back")
    if set(reads) != {_k(g["id"]) for g in plan["grants"].values()}:
        raise Refused("Grant read-back must cover exactly the eight planned grant IDs")
    for rid, entry in reads.items():
        entry = _readback(entry, rid)
        if entry["httpStatus"] != 404 or entry["errorCode"] not in GRANT_GONE:
            raise Refused(f"A planned grant exists before the roles stage: {rid}")
    inventory = _cap(capture, "principalInventory")
    for who in ("api", "worker"):
        if _inventory(_need(inventory, who, "principal inventory"), ids[who]["principal"], f"inventory {who}"):
            raise Refused(f"Window identity {who} already holds a grant at the network stage")
    return {"result": "PASS", "check": "verify-network",
            "principals": {w: ids[w]["principal"] for w in ids},
            "clientIds": {w: ids[w]["clientId"] for w in ids}, "dnsBinding": binding, "windowResources": count}


def _verify_data_scopes(plan, capture):
    """M1: the disposable scopes read back by exact ID after the roles apply."""
    reads = _by_id(_cap(capture, "dataScopes"), "data scope read-back")
    if set(reads) != {_k(v) for v in plan["dataScopes"].values()}:
        raise Refused("Data scope read-back must cover exactly the container, table and queue")
    for kind, rid in plan["dataScopes"].items():
        entry = _readback(reads[_k(rid)], rid)
        if entry["httpStatus"] != 200:
            raise Refused(f"Window {kind} does not exist after the roles apply")
        p = _get(entry["body"], rid, kind, f"window {kind}")
        if kind == "container":
            if p.get("publicAccess") != "None":
                raise Refused("Window container is public")
            _owned_tags(p.get("metadata"), plan, "Window container metadata (R4-03: full marker)")
        elif kind == "queue":
            _owned_tags(p.get("metadata"), plan, "Window queue metadata (R4-03: full marker)")
        elif (p.get("tableName") or "").lower() != rid.rsplit("/", 1)[-1].lower():
            raise Refused("Window table read-back does not name the table")


def verify_roles(plan, network_receipt, whatif_receipt, template_bytes, params_bytes, capture):
    """H1 stage 2. Capture: identities, grants (8 exact-ID GETs), dataScopes, effective inventory."""
    plan = _load_plan(plan)
    principals, clients = _persisted(plan, _receipt(plan, network_receipt, "verify-network", "Network receipt"))
    w = _receipt(plan, whatif_receipt, "what-if roles", "Roles what-if receipt")
    if w.get("principals") != principals:
        raise Refused("Roles preview was approved for other principals")
    _bytes_match(w, template_bytes, params_bytes, "Roles apply", _cap(capture, "applyRequest"), plan, "roles")
    ids = _window_identities(plan, capture, group_absent=False, require_owned=True)
    if {x: ids[x]["principal"] for x in ids} != principals or {x: ids[x]["clientId"] for x in ids} != clients:
        raise Refused("Window identities changed since the network stage")
    _grants_match(plan, capture, principals)
    _verify_data_scopes(plan, capture)
    _effective_equal(plan, capture, principals)
    return {"result": "PASS", "check": "verify-roles", "principals": principals, "clientIds": clients,
            "dataScopesCreated": sorted(_k(v) for v in plan["dataScopes"].values())}


def verify_full(plan, roles_receipt, capture):
    """H1 stage 3 / H4. Capture: observedAtUtc, everything verify-network reads (without grantReadback
    and principalInventory), grants, effective, dataScopes, apps, apiRevision, probeJob."""
    plan = _load_plan(plan)
    principals, clients = _persisted(plan, _receipt(plan, roles_receipt, "verify-roles", "Roles receipt"))
    observed = _cap(capture, "observedAtUtc")
    _before_stop(plan, _utc(observed, "observedAtUtc"), "The full-stage read-back")
    if set(plan["images"]) != {"api", "worker", "probe"}:
        raise Refused("The plan has no approved api, worker and probe digests, so the full stage cannot pass")
    _, binding, count = _network(plan, capture, "full", persisted=(principals, clients))
    _grants_match(plan, capture, principals)
    _verify_data_scopes(plan, capture)
    _effective_equal(plan, capture, principals)
    apps = _by_id(_cap(capture, "apps"), "apps")
    if set(apps) != {_k(x) for x in plan["apps"].values()}:
        raise Refused("App read-backs must cover exactly the API and the worker")
    fqdn = _verify_api(plan, apps[_k(plan["apps"]["api"])], _cap(capture, "apiRevision"), clients["api"])
    _verify_job(plan, apps[_k(plan["apps"]["worker"])], "worker", [plan["top"]["workerIdentity"]], clients["worker"])
    # Pre-review item 5: the probe job runs as both window identities, so it is verified like the worker
    # (it chooses its identity per check, so AZURE_CLIENT_ID is not pinned to one of them).
    _verify_job(plan, _cap(capture, "probeJob"), "probe",
                [plan["top"]["apiIdentity"], plan["top"]["workerIdentity"]], None)
    return {"result": "PASS", "check": "verify-full", "principals": principals, "clientIds": clients,
            "dnsBinding": binding, "apiFqdn": fqdn, "windowResources": count, "forwardTimeUtc": observed}


# ---------------------------------------------------------------- smoke (H3 forward, H4, Q3)
SMOKE_ROWS = {
    # name: (from the owner IP, accepted status, signed-in owner)
    "health": (True, {200}, False),
    "anonymous-project-route": (True, {401}, False),
    "owner-signed-in-read": (True, {200}, True),
    "studio-job-create": (True, {200, 201, 202}, True),
    "studio-job-complete": (True, {200}, True),
    "studio-download": (True, {200}, True),
    "off-ip-denied": (False, {403}, False),
}


def verify_smoke(plan, full_receipt, smoke):
    """Q3 / H4: the private Studio/API journey works for the signed-in owner from the owner IP, and is
    denied from another address, BEFORE the old route is closed.
    smoke = {runId, studioOrigin, rows: [{name, host, sourceIp, httpStatus, atUtc, signedIn, ...}]}."""
    plan = _load_plan(plan)
    full = _receipt(plan, full_receipt, "verify-full", "Full-stage receipt")
    fqdn, after = full.get("apiFqdn"), _utc(full.get("forwardTimeUtc"), "full-stage forwardTimeUtc")
    if not isinstance(smoke, dict) or smoke.get("runId") != plan["runId"]:
        raise Refused("Smoke results belong to another run")
    if not isinstance(fqdn, str) or smoke.get("studioOrigin") != f"https://{fqdn}":
        raise Refused("Studio is not pointed at the window API for the smoke check")
    rows = {}
    for row in smoke.get("rows") or []:
        row = row if isinstance(row, dict) else {}
        if row.get("name") in rows:
            raise Refused(f"Smoke row {row.get('name')} appears twice")
        rows[row.get("name")] = row
    if set(rows) != set(SMOKE_ROWS):
        raise Refused(f"Smoke rows must be exactly {sorted(SMOKE_ROWS)}")
    times = []
    for name, (from_owner, statuses, signed_in) in SMOKE_ROWS.items():
        row = rows[name]
        at = _utc(row.get("atUtc"), f"smoke {name} atUtc")
        if at <= after:
            raise Refused(f"Smoke {name} is older than the full-stage read-back")
        times.append((at, row["atUtc"]))
        if row.get("host") != fqdn:
            raise Refused(f"Smoke {name} did not call the window API")
        source = row.get("sourceIp")
        try:
            canonical = str(ipaddress.IPv4Address(source)) == source
        except (ipaddress.AddressValueError, TypeError, ValueError):
            canonical = False
        if not canonical or (source == plan["ownerIp"]) is not from_owner:
            raise Refused(f"Smoke {name} came from the wrong source address")
        if row.get("httpStatus") not in statuses:
            raise Refused(f"Smoke {name} returned {row.get('httpStatus')}")
        if row.get("signedIn") is not signed_in:
            raise Refused(f"Smoke {name} {'needs' if signed_in else 'must not use'} the signed-in owner")
    job, project = rows["studio-job-create"].get("jobId"), rows["studio-job-create"].get("projectId")
    if not job or not project or rows["studio-job-complete"].get("jobId") != job or \
            rows["studio-job-complete"].get("jobState") != "completed":
        raise Refused("The Studio job did not complete")
    # R3-08: one project and job, in order: create, then complete, then download.
    journey = [rows[n] for n in ("studio-job-create", "studio-job-complete", "studio-download")]
    if any(r.get("projectId") != project for r in journey) or \
            not (_utc(journey[0]["atUtc"], "create") < _utc(journey[1]["atUtc"], "complete")
                 < _utc(journey[2]["atUtc"], "download")):
        raise Refused("The Studio journey is not one project's job created, then completed, then downloaded")
    dl = rows["studio-download"]
    if dl.get("jobId") != job or not SHA_RE.match(dl.get("sha256") or "") or \
            not isinstance(dl.get("bytes"), int) or dl["bytes"] <= 0:
        raise Refused("The owner download is not the completed job's video")
    _before_stop(plan, max(times)[0], "The smoke check")
    return {"result": "PASS", "check": "verify-smoke", "apiFqdn": fqdn, "windowStudioOrigin": f"https://{fqdn}",
            "forwardTimeUtc": max(times)[1]}


# ---------------------------------------------------------------- snapshot (M3)
SNAPSHOT_FIELDS = {
    "storage": ("publicNetworkAccess", "networkRuleSet"),
    "vault": ("publicNetworkAccess", "networkAcls"),
    "registry": ("publicNetworkAccess", "networkRuleBypassOptions", "anonymousPullEnabled", "sku",
                 "networkRuleSet", "dataEndpointEnabled"),
    "oldApi": ("ingress", "routeFlags"),
}
ROUTE_FLAGS = ("ENABLE_VIDEO_DOWNLOADS",)


CRON_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
CRON_ITEM = re.compile(r"(\*|(\d+)(?:-(\d+))?)(?:/(\d+))?")


def _cron_ok(expr):
    """R4-05: a five-field cron expression whose every item is *, n, n-m, with an optional /step, in range."""
    if not isinstance(expr, str) or len(expr.split()) != 5:
        return False
    for field, (lo, hi) in zip(expr.split(), CRON_BOUNDS):
        for item in field.split(","):
            m = CRON_ITEM.fullmatch(item)
            if not m:
                return False
            nums = [int(x) for x in (m.group(2), m.group(3)) if x is not None]
            if any(not lo <= n <= hi for n in nums) or (len(nums) == 2 and nums[0] > nums[1]) or \
                    (m.group(4) is not None and int(m.group(4)) < 1):
                return False
    return True


def _rule_set(value, what, allow_null=False):
    if value is None and allow_null:
        return
    if not isinstance(value, dict) or value.get("defaultAction") not in ("Allow", "Deny"):
        raise Refused(f"Snapshot {what} must be a concrete rule set with defaultAction Allow or Deny (R4-05)")


def _trigger(cfg, what):
    """M3: a concrete trigger configuration."""
    if not isinstance(cfg, dict):
        raise Refused(f"{what} trigger is not an object")
    kind = cfg.get("triggerType")
    need = {"Manual": "manualTriggerConfig", "Schedule": "scheduleTriggerConfig",
            "Event": "eventTriggerConfig"}.get(kind)
    if need is None or not isinstance(cfg.get(need), dict):
        raise Refused(f"{what} trigger is not a concrete Manual, Schedule or Event configuration")
    if set(cfg) - {"triggerType", need}:
        raise Refused(f"{what} trigger carries another trigger type's configuration")
    if kind == "Schedule" and not _cron_ok(cfg[need].get("cronExpression")):
        raise Refused(f"{what} schedule has no valid five-field cron expression (R3-04, R4-05)")
    rules = (cfg[need].get("scale") or {}).get("rules") if kind == "Event" else None
    if kind == "Event" and (not isinstance(rules, list) or not rules or
                            not all(isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"]
                                    for r in rules)):
        raise Refused(f"{what} event trigger has no actionable named scale rules (R3-04)")
    if kind == "Manual" and not isinstance(cfg[need].get("parallelism"), int):
        raise Refused(f"{what} manual trigger has no parallelism (R3-04)")
    return cfg


def _project(plan, raw):
    """R3-10: project restore fields from raw exact-ID ARM GETs, each bound to its ID and type, so a
    value can't come from another resource. raw = {storage, vault, registry, oldApi: ARM GETs;
    oldJobs: {jobId: ARM GET}; studioOrigin: the owner's Studio setting, read now}."""
    prot = plan["protected"]
    st = _get(_need(raw, "storage", "read-back"), prot["storage"], "Microsoft.Storage/storageAccounts", "storage")
    kv = _get(_need(raw, "vault", "read-back"), prot["vault"], "Microsoft.KeyVault/vaults", "vault")
    reg_item = _need(raw, "registry", "read-back")
    reg = _get(reg_item, prot["registry"], "Microsoft.ContainerRegistry/registries", "registry")
    api = _get(_need(raw, "oldApi", "read-back"), prot["oldApi"], "containerApp", "old API")
    containers = (api.get("template") or {}).get("containers") or []
    env = {e.get("name"): e.get("value") for e in (containers[0].get("env") or [])} if len(containers) == 1 else {}
    jobs, runtime = {}, {"api": {"runningStatus": api.get("runningStatus"),
                                  "provisioningState": api.get("provisioningState")}, "jobs": {}}
    for rid, item in _by_id(_need(raw, "oldJobs", "read-back"), "read-back oldJobs").items():
        jp = _get(item, rid, "job", f"old job {rid}")
        runtime["jobs"][rid] = jp.get("provisioningState")
        cfg = jp.get("configuration") or {}
        kind = cfg.get("triggerType")
        key = {"Manual": "manualTriggerConfig", "Schedule": "scheduleTriggerConfig",
               "Event": "eventTriggerConfig"}.get(kind)
        jobs[rid] = {"triggerType": kind, **({key: cfg.get(key)} if key else {})}
    return {"storage": {"publicNetworkAccess": st.get("publicNetworkAccess"), "networkRuleSet": st.get("networkRuleSet")},
            "vault": {"publicNetworkAccess": kv.get("publicNetworkAccess"), "networkAcls": kv.get("networkAcls")},
            "registry": {"publicNetworkAccess": reg.get("publicNetworkAccess"),
                         "networkRuleBypassOptions": reg.get("networkRuleBypassOptions"),
                         "anonymousPullEnabled": reg.get("anonymousPullEnabled"),
                         "sku": (reg_item.get("sku") or {}).get("name"),
                         "networkRuleSet": reg.get("networkRuleSet"),
                         "dataEndpointEnabled": reg.get("dataEndpointEnabled")},
            "oldApi": {"ingress": (api.get("configuration") or {}).get("ingress"),
                       "routeFlags": {f: env.get(f, "<absent>") for f in ROUTE_FLAGS}},
            "oldJobs": jobs, "studioOrigin": _need(raw, "studioOrigin", "read-back"), "oldRuntime": runtime}


def _old_route_running(now):
    """Round 11 (R10 restore): the old route is converged and running, not merely configured."""
    rt = now.get("oldRuntime") or {}
    if (rt.get("api") or {}).get("runningStatus") != "Running" or \
            (rt.get("api") or {}).get("provisioningState") != "Succeeded" or \
            any(v != "Succeeded" for v in (rt.get("jobs") or {}).values()):
        raise Refused("The old API is not running, or the old route is not converged (round 11)")


def _fresh_old_route_proof(snapshot, fresh, after, observed):
    """Require a new successful, origin-bound read for each old-route proof operation."""
    expected = set(OLD_PATH_OPS)
    rows = _cap(fresh, "oldPathProof")
    if not isinstance(rows, list):
        raise Refused("Fresh old-route proof must be a list")
    host = snapshot["studioOrigin"].split("://", 1)[1]
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("op"), str) or row["op"] not in expected:
            raise Refused("Unexpected or duplicate fresh old-route proof")
        expected.remove(row["op"])
        if row["op"] == "ownerBlobRead" and snapshot["oldApi"]["routeFlags"]["ENABLE_VIDEO_DOWNLOADS"] != "true":
            if row.get("outcome") == "n/a-route-off":
                continue
        if (row.get("host") != host or row.get("httpStatus") != 200 or row.get("outcome") != "ok"
                or not isinstance(row.get("fixture"), str) or not row["fixture"]
                or not after < _utc(row.get("atUtc"), "fresh old-route proof time") <= observed):
            raise Refused("The fresh old-route proof is stale or does not match the restored origin")
    if expected:
        raise Refused("Fresh old-route proof does not cover the entire old route")


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise Refused(f"JSON input repeats the key {key!r} (L-16: duplicate keys are never collapsed)")
        out[key] = value
    return out


def strict_json(data):
    """Parse JSON bytes, refusing duplicate object keys anywhere (L-16)."""
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_no_duplicate_keys)


def _snapshot(plan, snapshot_bytes):
    if hashlib.sha256(snapshot_bytes).hexdigest() != plan["snapshotSha256"]:
        raise Refused("Snapshot bytes do not match the digest recorded in the plan")
    try:
        snapshot = strict_json(snapshot_bytes)
    except (UnicodeDecodeError, ValueError):
        raise Refused("Snapshot bytes are not JSON (R3-04)") from None
    if not isinstance(snapshot, dict) or set(snapshot) != set(SNAPSHOT_FIELDS) | {
            "oldJobs", "oldEnvironmentJobInventory", "studioOrigin"}:
        raise Refused("Snapshot must hold exactly the class D/E fields, oldApi, oldJobs, "
                      "oldEnvironmentJobInventory and studioOrigin")
    for key, fields in SNAPSHOT_FIELDS.items():
        if not isinstance(snapshot[key], dict) or set(snapshot[key]) != set(fields):
            raise Refused(f"Snapshot {key} must hold exactly {', '.join(fields)}")
    flags = snapshot["oldApi"]["routeFlags"]
    if not isinstance(flags, dict) or set(flags) != set(ROUTE_FLAGS) or \
            any(v not in ("true", "false") for v in flags.values()):
        raise Refused("Snapshot oldApi.routeFlags must record ENABLE_VIDEO_DOWNLOADS explicitly as true or false (R3-04)")
    ingress = snapshot["oldApi"]["ingress"]
    port = ingress.get("targetPort") if isinstance(ingress, dict) else None
    if not isinstance(ingress, dict) or not isinstance(ingress.get("external"), bool) or \
            not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise Refused("Snapshot old API ingress must be the concrete ingress to restore, port 1-65535 (R3-04, R4-05)")
    for key in ("storage", "vault", "registry"):
        if snapshot[key]["publicNetworkAccess"] not in ("Enabled", "Disabled"):
            raise Refused(f"Snapshot {key}.publicNetworkAccess must be Enabled or Disabled (R3-04)")
    if snapshot["registry"]["sku"] not in ("Basic", "Standard", "Premium") or \
            not isinstance(snapshot["registry"]["anonymousPullEnabled"], bool) or \
            not isinstance(snapshot["registry"]["dataEndpointEnabled"], bool):
        raise Refused("Snapshot registry SKU and flags must be concrete (R3-04)")
    # R4-05: every setting the runner restores is concrete.
    _rule_set(snapshot["storage"]["networkRuleSet"], "storage.networkRuleSet")
    _rule_set(snapshot["vault"]["networkAcls"], "vault.networkAcls", allow_null=True)
    _rule_set(snapshot["registry"]["networkRuleSet"], "registry.networkRuleSet",
              allow_null=snapshot["registry"]["sku"] != "Premium")
    if snapshot["registry"]["networkRuleBypassOptions"] not in ("AzureServices", "None"):
        raise Refused("Snapshot registry.networkRuleBypassOptions must be AzureServices or None (R4-05)")
    planned = {_k(j) for j in plan["rollback"]["oldJobs"]}
    inventory = snapshot["oldEnvironmentJobInventory"]
    if not isinstance(inventory, list) or \
            [_k(_check_id(x, "inventoried job")) for x in inventory] != sorted(planned) or len(inventory) != len(planned):
        raise Refused("Snapshot job inventory of cae-textvideo-dev differs from the plan's oldJobs (M3)")
    jobs = _by_id(snapshot["oldJobs"], "snapshot oldJobs")
    if set(jobs) != planned:
        raise Refused("Snapshot must record every old job named in the plan, and no other")
    for rid, cfg in jobs.items():
        _trigger(cfg, f"snapshot {rid}")
    if snapshot["studioOrigin"] != plan["rollback"]["studioOrigin"]:
        raise Refused("Snapshot Studio origin differs from the plan")
    return snapshot, jobs


def _same(key, field, value, want):
    """Pre-review item 8: a Basic registry reports networkRuleSet null; once Premium, ARM may report the
    equivalent open default. Those two are the same rule set; anything else is compared exactly.
    (To be confirmed at the first read-only live step.)"""
    if key == "registry" and field == "networkRuleSet":
        def norm(v):
            if v is None:
                return {"defaultAction": "Allow", "ipRules": [], "virtualNetworkRules": []}
            if isinstance(v, dict):
                return {"defaultAction": v.get("defaultAction"), "ipRules": v.get("ipRules") or [],
                        "virtualNetworkRules": v.get("virtualNetworkRules") or [],
                        **{k: x for k, x in v.items() if k not in ("defaultAction", "ipRules", "virtualNetworkRules")}}
            return v
        return norm(value) == norm(want)
    return value == want


def _shared_equal(snapshot, now, with_sku):
    for key in ("storage", "vault", "registry"):
        for field in SNAPSHOT_FIELDS[key]:
            if field == "sku" and not with_sku:
                continue
            if not _same(key, field, _need(_need(now, key, "read-back"), field, key), snapshot[key][field]):
                raise Refused(f"{key}.{field} is not back to the snapshot")


def _old_path_equal(snapshot, jobs, now):
    old = _need(now, "oldApi", "read-back")
    if _need(old, "ingress", "oldApi") != snapshot["oldApi"]["ingress"] or \
            _need(old, "routeFlags", "oldApi") != snapshot["oldApi"]["routeFlags"]:
        raise Refused("Old API ingress or route flags are not back to the snapshot")
    now_jobs = _by_id(_need(now, "oldJobs", "read-back"), "read-back oldJobs")
    if set(now_jobs) != set(jobs):  # M3: exact read-back keys
        raise Refused("Old job read-back must cover exactly the snapshotted jobs")
    for rid, cfg in jobs.items():
        if _trigger(now_jobs[rid], f"read-back {rid}") != cfg:
            raise Refused(f"Old job trigger not back to the snapshot: {rid}")


def _no_running(executions, job_ids, what):
    executions = _by_id(executions, f"{what} executions")
    if set(executions) != set(job_ids):
        raise Refused(f"{what} executions must be listed for exactly the expected jobs")
    for job, items in executions.items():
        for rid, item in _list_by_id(items, f"executions of {job}").items():
            if not rid.startswith(job + "/executions/"):
                raise Refused(f"Execution {rid} is not under {job}")
            status = _get(item, rid, "execution").get("status")
            if status not in TERMINAL_EXECUTION:
                raise Refused(f"{what} execution still running: {rid} ({status})")


def verify_public_off(plan, smoke_receipt, snapshot_bytes, capture):
    """M2: the public-off configuration read-back the outside pairs are compared against, with the old path
    closed and drained. Capture: observedAtUtc, readback {storage, vault, registry, oldApi, oldJobs},
    executions {oldJobId: [...]}."""
    plan = _load_plan(plan)
    smoke = _receipt(plan, smoke_receipt, "verify-smoke", "Smoke receipt")
    snapshot, jobs = _snapshot(plan, snapshot_bytes)
    observed = _cap(capture, "observedAtUtc")
    at = _utc(observed, "observedAtUtc")
    _before_stop(plan, at, "The public-off read-back")
    if _utc(smoke.get("forwardTimeUtc"), "smoke forwardTimeUtc") >= at:
        raise Refused("The smoke check did not finish before the old route was closed (Q3)")
    # R3-08: the validated smoke receipt was journaled BEFORE the first old-path close mutation, and this
    # read-back follows the journaled public-off.
    entries, _, open_intent = _journal(plan, _cap(capture, "journal"))
    close = _first(entries, "old-close", "intent")
    smokes = [e for e in entries if e["kind"] == "smoke" and (close is None or e["seq"] < close["seq"])]
    smoked = smokes[-1] if smokes else None  # round-5 pre-review: the LAST smoke before the first close
    if smoked is not None and close is not None and any(
            e["kind"] in FORWARD_MUTATIONS - {"studio-switch"} for e in entries if smoked["seq"] < e["seq"] < close["seq"]):
        raise Refused("A window mutation ran after the smoke record and before the first close (R4-08)")
    if smoked is None or smoked["detail"].get("receiptSha256") != canonical_sha(smoke_receipt) or \
            close is None or smoked["seq"] > close["seq"] or \
            not _utc(smoke.get("forwardTimeUtc"), "smoke forwardTimeUtc") <= smoked["at"] < close["at"]:
        raise Refused("The smoke receipt was not journaled (outcome ok) after smoke finished and before the first"
                      " old-path close (R3-08, R4-08)")
    done = [e for e in entries if e["kind"] == "public-off" and e["phase"] == "done" and e.get("outcome") == "ok"]
    if not done or open_intent or at <= done[-1]["at"]:
        raise Refused("The public-off read-back does not follow a completed public-off with nothing in flight")
    now = _project(plan, _cap(capture, "readback"))
    off = {"storage": {"publicNetworkAccess": "Disabled"}, "vault": {"publicNetworkAccess": "Disabled"},
           "registry": {"publicNetworkAccess": "Disabled", "networkRuleBypassOptions": "None",
                        "anonymousPullEnabled": False, "sku": "Premium"}}
    for key, fields in off.items():
        for field in SNAPSHOT_FIELDS[key]:
            value = _need(_need(now, key, "read-back"), field, key)
            if not _same(key, field, value, fields.get(field, snapshot[key][field])):
                raise Refused(f"{key}.{field} is not as the public-off step sets it (class D off, class E untouched)")
    old = _need(now, "oldApi", "read-back")
    if _need(old, "ingress", "oldApi") is not None:
        raise Refused("Old API ingress is not closed")
    if _need(old, "routeFlags", "oldApi") != snapshot["oldApi"]["routeFlags"]:
        raise Refused("Old API route flags changed")
    now_jobs = _by_id(_need(now, "oldJobs", "read-back"), "read-back oldJobs")
    if set(now_jobs) != set(jobs) or any(_trigger(c, rid)["triggerType"] != "Manual" for rid, c in now_jobs.items()):
        raise Refused("Every old job must be manual while the old path is closed")
    _no_running(_cap(capture, "executions"), set(jobs), "old job")
    return {"result": "PASS", "check": "verify-public-off", "observedAtUtc": observed, "forwardTimeUtc": observed,
            "windowStudioOrigin": smoke.get("windowStudioOrigin")}


# ---------------------------------------------------------------- probes (Q2, M2)
LOGIN_HOST, DATA_HOST = FQDNS["registry"]
REQUIRED_INSIDE = {
    ("worker", "blob", "write"), ("worker", "blob", "read"), ("api", "blob", "read"),
    ("api", "table", "write"), ("worker", "table", "write"),
    ("api", "queue", "send"), ("worker", "queue", "receive"), ("worker", "queue", "renew"),
    ("worker", "queue", "delete"),
    ("api", "registry", "pull-manifest"), ("worker", "registry", "pull-manifest"),
    ("api", "registry", "pull-blob"), ("worker", "registry", "pull-blob"),
    ("anonymous", "vault", "reach"),
}
REQUIRED_DENIED = {("api", "blob", "write"), ("api", "queue", "receive"),
                   ("api", "blob", "read-evidence"), ("worker", "blob", "read-evidence"),
                   ("worker", "table", "read-shared"), ("api", "table", "read-shared")}


def _probe_host(dep, op):
    """M2: ACR manifests come from the login host, layers from the data host."""
    if dep == "registry":
        return DATA_HOST if op == "pull-blob" else LOGIN_HOST
    return FQDNS[dep][0]


def _arm_time(text, what):
    """An ARM timestamp (ISO 8601 with offset or Z, optional fraction) as an aware datetime."""
    try:
        at = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise Refused(f"{what} is not an ISO 8601 time") from None
    if at.tzinfo is None:
        raise Refused(f"{what} has no time zone")
    return at


def _outside_pins(plan):
    """R3-09: each outside pair's exact command, identity, fixture and service-specific statuses."""
    prot = plan["protected"]
    storage_after = lambda r: r.get("httpStatus") == 403 and r.get("errorCode") == "AuthorizationFailure"  # noqa: E731
    return {
        "blob": ("az storage blob download", "owner", lambda f: f == f"{prot['evidenceContainer']}/SHA256SUMS.txt",
                 lambda r: r.get("outcome") == "ok" and r.get("httpStatus") == 200, storage_after),
        "table": ("az storage entity show", "owner",
                  lambda f: isinstance(f, str) and _k(f).startswith(_k(prot["jobsTable"]) + "/") and f.count("/") >
                  prot["jobsTable"].count("/") + 1,
                  lambda r: r.get("outcome") == "ok" and r.get("httpStatus") == 200, storage_after),
        "registry": ("az acr manifest list-metadata", "owner", lambda f: f == f"{prot['registry']}/repositories/textvideo-api",
                     lambda r: r.get("outcome") == "ok" and r.get("httpStatus") == 200,
                     lambda r: r.get("httpStatus") == 403 and r.get("errorCode") == "DENIED"
                     and "is not allowed access" in (r.get("message") or "")),
        "queue": ("GET queue service properties", "anonymous", lambda f: f == f"{prot['storage']}/queueServices/default",
                  lambda r: r.get("outcome") == "reached" and (r.get("httpStatus"), r.get("errorCode")) in
                  {(401, "NoAuthenticationInformation"), (403, "AuthenticationFailed")}, storage_after),
        "vault": ("GET vault secrets list", "anonymous", lambda f: f == prot["vault"],
                  lambda r: r.get("outcome") == "reached" and r.get("httpStatus") == 401,
                  lambda r: r.get("httpStatus") == 403 and r.get("innerErrorCode") == "ForbiddenByFirewall"),
    }


def _outside_rows(rows, when, observed, floor):
    out = {}
    for o in rows or []:
        o = o if isinstance(o, dict) else {}
        dep = o.get("dependency")
        if dep not in ENDPOINT_GROUPS or dep in out:
            raise Refused(f"Outside {when} rows must name each dependency exactly once")
        at = _utc(o.get("atUtc"), f"outside {when} atUtc")
        if (when == "before" and at >= observed) or (when == "after" and at <= observed):
            raise Refused(f"Outside {when} row {dep} is on the wrong side of the public-off read-back")
        if at <= floor:  # L-19: a baseline older than the window's full-stage read-back is stale
            raise Refused(f"Outside {when} row {dep} is older than the full-stage read-back")
        out[dep] = o
    if set(out) != set(ENDPOINT_GROUPS):
        raise Refused(f"Outside {when} rows must cover all five dependencies")
    return out


def _inside_scope(plan, dep, op):
    """R3-09: the exact resource each inside operation acts on."""
    prot, data = plan["protected"], plan["dataScopes"]
    if op == "read-evidence":
        return prot["evidenceContainer"]
    if op == "read-shared":
        return prot["jobsTable"]
    return {"blob": data["container"], "table": data["table"], "queue": data["queue"],
            "registry": prot["registry"], "vault": prot["vault"]}[dep]


def verify_probe(plan, full_receipt, smoke_receipt, public_receipt, probe, outside):
    plan = _load_plan(plan)
    full = _receipt(plan, full_receipt, "verify-full", "Full-stage receipt")
    binding, principals = full.get("dnsBinding") or {}, full.get("principals") or {}
    smoke = _receipt(plan, smoke_receipt, "verify-smoke", "Smoke receipt")
    observed = _utc(_receipt(plan, public_receipt, "verify-public-off", "Public-off receipt").get("observedAtUtc"),
                    "public-off observedAtUtc")
    if not isinstance(probe, dict) or probe.get("runId") != plan["runId"] or \
            not isinstance(outside, dict) or outside.get("runId") != plan["runId"]:
        raise Refused("Probe results belong to another run")
    # R3-09: the exact execution GET, completed, after the public-off read-back and before the stop time.
    execution = probe.get("execution")
    exec_id = execution.get("id") if isinstance(execution, dict) and isinstance(execution.get("id"), str) else ""
    if not _k(exec_id).startswith(_k(plan["probeJob"]) + "/executions/"):
        raise Refused("Probe evidence is not bound to an execution of the planned probe job")
    # Round 10 (R9-04, D126): the probe execution is one a journaled launch of the planned probe job produced.
    launches = _journal(plan, probe.get("journal"))[0]
    if not any(e["kind"] == "job-start" and e["phase"] == "done" and e.get("outcome") == "ok" and
               _k(str(e["detail"].get("executionId") or "")) == _k(exec_id) for e in launches) and \
            not any(e["kind"] == "reconcile" and e["detail"].get("disposition") == "execution-terminal" and
                    _k(str(e["detail"]["executionRead"].get("id") or "")) == _k(exec_id) for e in launches):
        raise Refused("The probe execution is not one a journaled launch produced (R9-04)")
    ep = _get(execution, exec_id, "execution", "probe execution")
    started, ended = _arm_time(ep.get("startTime"), "probe startTime"), _arm_time(ep.get("endTime"), "probe endTime")
    if ep.get("status") != "Succeeded" or started <= observed or ended < started:
        raise Refused("The probe execution did not succeed after the public-off configuration read-back")
    _before_stop(plan, ended, "The probe execution")
    rows = probe.get("results")
    if not isinstance(rows, list):
        raise Refused("Probe results must be a list")
    seen_ok, seen_denied, dns = set(), set(), set()
    for r in rows:
        if not isinstance(r, dict) or r.get("execution") != exec_id:
            raise Refused("A probe row is not from the bound execution")
        if not started <= _utc(r.get("atUtc"), "probe row atUtc") <= ended:
            raise Refused("A probe row is outside its execution's start and end")
        dep, fqdn = r.get("dependency"), (r.get("fqdn") or "").lower()
        if dep not in ENDPOINT_GROUPS or fqdn not in FQDNS[dep]:
            raise Refused(f"Probe row for an unknown dependency or host: {dep} {fqdn}")
        want = binding.get(fqdn, {}).get("ip")
        if not want or r.get("resolvedIp") != want or (r.get("kind") != "dns" and r.get("peerIp") != want):
            raise Refused(f"{fqdn} did not resolve to and connect through its own endpoint NIC")
        if r.get("kind") == "dns":
            if fqdn in dns:
                raise Refused(f"DNS row for {fqdn} appears twice")
            dns.add(fqdn)
            continue
        key = (r.get("identity"), dep, r.get("operation"))
        if key in seen_ok | seen_denied:
            raise Refused(f"Probe row {key} appears twice")
        if fqdn != _probe_host(dep, r.get("operation")):
            raise Refused(f"Probe row {key} used another host than {_probe_host(dep, r.get('operation'))}")
        principal = principals.get(key[0]) if key[0] in ("api", "worker") else None
        if r.get("principal") != principal or key[0] not in ("api", "worker", "anonymous") or \
                _k(str(r.get("scope") or "")) != _k(_inside_scope(plan, dep, r.get("operation"))):
            raise Refused(f"Probe row {key} is not bound to its exact principal and resource scope (R3-09)")
        if r.get("kind") == "op" and r.get("outcome") == "ok":
            if key == ("anonymous", "vault", "reach"):
                if r.get("httpStatus") != 401:
                    raise Refused("Vault reachability must be the anonymous 401 challenge")
            elif not isinstance(r.get("httpStatus"), int) or not 200 <= r["httpStatus"] < 300:
                raise Refused(f"Inside success {key} is not a 2xx")
            seen_ok.add(key)
        elif r.get("kind") == "op" and r.get("outcome") == "denied":
            if r.get("errorCode") != "AuthorizationPermissionMismatch" or r.get("httpStatus") != 403:
                raise Refused(f"Least-privilege denial is not an RBAC denial: {key}")
            seen_denied.add(key)
        else:
            raise Refused(f"Unknown probe row: {key}")
    every_fqdn = {f for hosts in FQDNS.values() for f in hosts}
    if dns != every_fqdn:
        raise Refused(f"DNS not probed for {sorted(every_fqdn - dns)[:1]}")
    if seen_ok != REQUIRED_INSIDE or seen_denied != REQUIRED_DENIED:
        missing = sorted((REQUIRED_INSIDE - seen_ok) | (REQUIRED_DENIED - seen_denied))
        extra = sorted((seen_ok - REQUIRED_INSIDE) | (seen_denied - REQUIRED_DENIED))
        raise Refused(f"Inside checks differ from the required set: missing {missing[:1]}, unexpected {extra[:1]}")
    # Outside: the pinned command, identity and fixture, before and after the public-off read-back (R3-09).
    floor = _utc(full.get("forwardTimeUtc"), "full-stage forwardTimeUtc")
    befores = _outside_rows(outside.get("before"), "before", observed, floor)
    afters = _outside_rows(outside.get("after"), "after", observed, floor)
    report = {}
    for dep, (command, identity, fixture_ok, before_ok, after_ok) in _outside_pins(plan).items():
        before, after = befores[dep], afters[dep]
        for row in (before, after):
            if row.get("command") != command or row.get("identity") != identity or not fixture_ok(row.get("fixture")):
                raise Refused(f"{dep}: outside rows must use the pinned command, identity and fixture (R3-09)")
        if before.get("fixture") != after.get("fixture"):
            raise Refused(f"{dep}: the before and after rows use different fixtures")
        if not before_ok(before):
            raise Refused(f"{dep}: the before row is not that service's expected baseline (R3-09)")
        if not after_ok(after):
            raise Refused(f"{dep}: after public-off the error is not that service's network denial")
        report[dep] = "authenticated network denial" if identity == "owner" else \
            "reachability only (anonymous; not a same-identity proof)"
    last = max([_utc(o.get("atUtc"), "after atUtc") for o in afters.values()] + [ended])
    _before_stop(plan, last, "The outside checks")
    return {"result": "PASS", "check": "probes", "outsidePairs": report, "probeExecution": exec_id,
            "windowStudioOrigin": smoke.get("windowStudioOrigin"),
            "forwardTimeUtc": last.strftime("%Y-%m-%dT%H:%M:%SZ")}


# ---------------------------------------------------------------- quiesce and restore (H3, M3)
def _fenced(plan, writer, entries=None):
    """H3 / R3-02: the departing window writer is fenced, read now, in a converged state.
    writer = {observedAtUtc, windowGroupReadback, apps {api, worker, probe read-backs},
    executions {jobId: [...]} for exactly the window jobs that exist}.
    - The API is absent, or provisioned (Succeeded), stopped (runningStatus Stopped) and without ingress.
    - Each job is absent, or provisioned, Manual, with no running execution.
    - A 404 counts as fenced; ResourceGroupNotFound only when the window group reads back absent.
    - With the run journal: the read is later than every journaled entry, and no mutation is in flight."""
    observed = _cap(writer, "observedAtUtc")
    at = _utc(observed, "writer observedAtUtc")
    if entries is not None:
        journal, _, open_intent = entries
        if open_intent:
            raise Refused(f"A mutation is still in flight ({sorted(open_intent)[0]}); fence after it settles")
        if journal and at <= journal[-1]["at"]:
            raise Refused("The writer read-back is older than the last journaled mutation (R3-02)")
    group = _readback(_cap(writer, "windowGroupReadback"), "window group")
    group_absent = group["httpStatus"] == 404 and group["errorCode"] == "ResourceGroupNotFound"
    reads = _by_id(_cap(writer, "apps"), "app read-back")
    targets = {_k(plan["apps"]["api"]): "containerApp", _k(plan["apps"]["worker"]): "job",
               _k(plan["probeJob"]): "job"}
    if set(reads) != set(targets):
        raise Refused("Writer read-back must cover exactly the window API, worker and probe")
    present_jobs = set()
    for rid, kind in targets.items():
        entry = _readback(reads[rid], rid)
        if entry["httpStatus"] == 404 and (entry["errorCode"] == "ResourceNotFound" or
                                           (entry["errorCode"] == "ResourceGroupNotFound" and group_absent)):
            continue  # gone: fenced
        if entry["httpStatus"] != 200:
            raise Refused(f"Window writer state unknown: {rid}")
        p = _get(entry["body"], rid, kind)
        config = p.get("configuration")
        if p.get("provisioningState") != "Succeeded" or not isinstance(config, dict):
            raise Refused(f"Window writer is not in a converged, readable state: {rid} (R3-02)")
        if kind == "containerApp":
            if "ingress" not in config or config["ingress"] is not None or p.get("runningStatus") != "Stopped":
                raise Refused("Window API is not stopped with its ingress closed (R3-02)")
        else:
            if config.get("triggerType") != "Manual":
                raise Refused(f"Window job is not manual: {rid}")
            present_jobs.add(rid)
    _no_running(_cap(writer, "executions"), present_jobs, "window")
    # Round 10 (R9-03): each window job's execution listing is complete: a page chain from the exact unfiltered
    # executions URL whose pages hold exactly the executions captured.
    listings = _by_id(_cap(writer, "executions"), "window executions")
    pages = _by_id(_cap(writer, "executionPages"), "window execution pages")
    if set(pages) != set(present_jobs):  # round 11: no paging evidence for a job that reads absent, or missing
        raise Refused("Execution page chains must cover exactly the window jobs that exist (round 11)")
    for job in present_jobs:
        _bound_chain(pages.get(job), f"{ARM}{job}/executions", listings[job], f"executions of {job}")
    return at, observed


def verify_quiesce(plan, capture):
    """Rollback step 1 receipt. Capture: the writer read-back (see _fenced) and the run journal."""
    plan = _load_plan(plan)
    _, observed = _fenced(plan, capture, _journal(plan, _cap(capture, "journal")))
    return {"result": "PASS", "check": "verify-quiesce", "observedAtUtc": observed}


def gate_old_intake(plan, public_receipt, capture):
    """R3-02 / R4-01 / R4-02: the gate the runner must hold BEFORE it reopens any old intake.
    Capture: journal, writer (see _fenced), rolesDeployment, windowDeployments (while the group exists),
    deploymentsObservedAtUtc (when the deployment reads were taken).
    - Every dispatch the journal records is settled: nothing in flight, no unknown outcome left unreconciled,
      and every journaled deployment is terminal in ARM (a dispatched one missing from the reads is not).
    - The window group reads back 200 or 404 ResourceGroupNotFound; anything else is unknown.
    - The writer read follows the deployment reads, which follow the last journal entry.
    - The public-restored receipt is later than the last public-off/public-restore (R4-04).
    - May be taken again after a partial reopen: re-fence, then a new gate (Scott, D87 Q2).
    The runner journals an `old-intake-gate` record naming this receipt before any reopen dispatch."""
    plan = _load_plan(plan)
    public = _receipt(plan, public_receipt, "restore (public-restored)", "Public-restore receipt")
    entries = _journal(plan, _cap(capture, "journal"))
    journal, head, _ = entries
    if _unresolved(journal):
        raise Refused("Old intake stays fenced: a dispatch with an unknown outcome is not reconciled (R4-01)")
    writer = _cap(capture, "writer")
    at, observed = _fenced(plan, writer, entries)
    if any(e["kind"] == "studio-restore" for e in journal):
        raise Refused("Studio was touched before the gate (R3-02)")
    if not any(e["kind"] == "rollback-start" for e in journal):
        raise Refused("Old intake stays fenced: the journal has no rollback-start record (R6-02)")
    shared_at = _settled_after(journal, {"public-off", "public-restore"})  # R5-01: incl. their reconciles
    if shared_at and _utc(public.get("observedAtUtc"), "public-restored observedAtUtc") <= shared_at:
        raise Refused("The public-restored receipt is older than the last shared-network change or its"
                      " reconciliation (R4-04, R5-01)")
    group = _readback(_cap(writer, "windowGroupReadback"), "window group")
    group_present = group["httpStatus"] == 200
    if not group_present and not (group["httpStatus"] == 404 and group["errorCode"] == "ResourceGroupNotFound"):
        raise Refused("Old intake stays fenced: the window group's state is unknown (R4-01)")
    deps_at = _utc(_cap(capture, "deploymentsObservedAtUtc"), "deploymentsObservedAtUtc")
    if (journal and deps_at <= journal[-1]["at"]) or at <= deps_at:
        raise Refused("The deployment reads must follow the journal and precede the writer read (R4-01)")
    unknown = []
    listed = _deployments(plan, capture, group_present, unknown)
    if unknown:
        raise Refused("Old intake stays fenced: " + "; ".join(sorted(unknown)[:2]))
    roles = _readback(_cap(capture, "rolesDeployment"), "roles deployment")
    dispatched = _dispatched_deployments(journal)
    # Round-6 pre-review M-2: a deployment whose only attempts were reconciled not-sent must not exist in ARM.
    for dep in _not_sent_deployments(journal) - dispatched:
        if (dep == _k(plan["deployments"]["roles"]) and roles["httpStatus"] == 200) or \
                (dep != _k(plan["deployments"]["roles"]) and group_present and dep in (listed or {})):
            raise Refused(f"Old intake stays fenced: {dep} was reconciled not-sent but exists (M-2)")
    # Round 10 (R9-04): every execution any launch produced is read by exact ID now: terminal, with an end time.
    # A launch that is ok, or settled on its execution, is never inferred finished from a listing.
    launched = {_k(str(e["detail"]["executionId"])) for e in journal
                if e["kind"] == "job-start" and e["phase"] == "done" and e["detail"].get("executionId")} | \
        {_k(str(e["detail"]["executionRead"]["id"])) for e in journal if e["kind"] == "reconcile" and
         e["detail"].get("disposition") == "execution-terminal"}
    proven = {_k(str(e["detail"]["executionRead"]["id"])) for e in journal if e["kind"] == "reconcile" and
              e["detail"].get("disposition") == "execution-terminal"}
    intents = {e["detail"]["attemptId"]: e["at"] for e in journal if e["kind"] == "job-start" and e["phase"] == "intent"}
    launch_at = {_k(str(e["detail"]["executionId"])): intents.get(e["detail"]["attemptId"]) for e in journal
                 if e["kind"] == "job-start" and e["phase"] == "done" and e["detail"].get("executionId")}
    # Pre-review M1: the probe job's listing is looked up case-insensitively, and must exist if the job does.
    execs = _by_id(_cap(writer, "executions"), "executions")
    probe_read = _readback(_by_id(_cap(writer, "apps"), "app read-back")[_k(plan["probeJob"])], plan["probeJob"])
    if probe_read["httpStatus"] == 200 and _k(plan["probeJob"]) not in execs:
        raise Refused("Old intake stays fenced: the probe job is present but its executions are not listed (round 11)")
    probe_list = _list_by_id(execs.get(_k(plan["probeJob"]), []), "probe executions")
    reads = _by_id(_cap(capture, "executionReads"), "execution reads") if launched else {}
    for eid in launched:
        try:
            rd = _readback(reads.get(eid), eid)
            if (rd["httpStatus"] == 404 and rd["errorCode"] == "ResourceNotFound"
                    and eid in proven and eid not in probe_list):
                continue  # round 11: kept terminal proof when the execution record is no longer listable
            if rd["httpStatus"] != 200:
                raise Refused("not readable")
            ex = _get(rd["body"], eid, "execution")
            start = _arm_time(ex.get("startTime"), "execution startTime")
            end = _arm_time(ex.get("endTime"), "execution endTime")
            # round 11: intent <= start <= end <= observation
            if ex.get("status") not in TERMINAL_EXECUTION or not start <= end <= at or \
                    (launch_at.get(eid) is not None and start < launch_at[eid]):
                raise Refused("not terminal or out of order")
        except Refused:
            raise Refused(f"Old intake stays fenced: launched execution {eid} has no exact terminal read (R9-04)")
    # Round 11 (launch <-> execution correlation): every probe execution that started at or after the run's
    # first launch is claimed by exactly one journaled launch; an unclaimed one may be a lost launch's.
    if intents:
        first = min(intents.values())
        for eid, item in probe_list.items():
            try:
                started = _arm_time(_get(item, eid, "execution").get("startTime"), "execution startTime")
            except Refused:
                raise Refused(f"Old intake stays fenced: probe execution {eid} has no start time (round 11)")
            if started >= first and eid not in launched:
                raise Refused(f"Old intake stays fenced: probe execution {eid} is not claimed by a launch (round 11)")
    latest = {}
    _, unsent = _deployment_attempts(journal)  # pre-review H1: an unsent or rejected retry is not a dispatch
    for e in journal:
        if e["kind"] in DEPLOYMENT_KINDS and e["phase"] == "intent" and _k(e["detail"]["target"]) in dispatched \
                and e["detail"]["attemptId"] not in unsent:
            latest[_k(e["detail"]["target"])] = e["at"]
    rows = {}
    for src in ([roles["body"]] if roles["httpStatus"] == 200 else []) + \
            (((_readback(_cap(capture, "windowDeployments"), "window deployments")["body"] or {}).get("value") or [])
             if group_present else []):
        if isinstance(src, dict) and isinstance(src.get("id"), str):
            rows[_k(src["id"])] = (src.get("properties") or {}).get("timestamp")
    for dep, at_ in latest.items():
        if dep in rows and (not isinstance(rows[dep], str) or _arm_time(rows[dep], "deployment timestamp") < at_):
            raise Refused(f"Old intake stays fenced: {dep}'s terminal row predates its latest dispatch (round 11)")
    for dep in dispatched:
        if dep == _k(plan["deployments"]["roles"]):
            if roles["httpStatus"] != 200:
                raise Refused("Old intake stays fenced: the dispatched roles deployment is not readable (R4-01)")
        elif group_present and dep not in (listed or {}):
            raise Refused(f"Old intake stays fenced: dispatched deployment {dep} is not in the listing (R4-01)")
    return {"result": "PASS", "check": "old-intake-gate", "gateAtUtc": observed,
            "journalSeq": journal[-1]["seq"] if journal else 0, "journalHeadSha256": head}


def _head(plan, journal):
    if not journal:
        return 0, hashlib.sha256(f"a18-journal:{plan['runId']}".encode()).hexdigest()
    return journal[-1]["seq"], canonical_sha({k: v for k, v in journal[-1].items() if k != "at"})


RESTORE_STAGES = ("public-restored", "old-path-proven", "studio-restored", "acr-sku-restored")
OLD_PATH_OPS = ("health", "signedInJobRead", "ownerBlobRead")


def _journal_since(plan, capture, gate):
    """The journal, unchanged up to the gate's head, and the entries after it."""
    journal, _, open_intent = _journal(plan, _cap(capture, "journal"))
    seq = gate.get("journalSeq")
    if not isinstance(seq, int) or seq > len(journal) or \
            (seq and canonical_sha({k: v for k, v in journal[seq - 1].items() if k != "at"}) !=
             gate.get("journalHeadSha256")) or \
            (not seq and gate.get("journalHeadSha256") !=
             hashlib.sha256(f"a18-journal:{plan['runId']}".encode()).hexdigest()):
        raise Refused("The run journal changed before the gate's head")
    return journal[seq:], open_intent


def _studio_expected(plan, snapshot, journal, full_receipt):
    """R3-01: where Studio may point now, from the journaled switch (a stop between intent and done is
    reconciled by the fresh read: either side of the switch is accepted). Pre-review M4: every switch entry
    carries the same {from, to}, from the snapshot origin to https://<the verify-full API FQDN>."""
    switches = [e for e in journal if e["kind"] == "studio-switch"]
    if not switches:
        return {snapshot["studioOrigin"]}
    full = _receipt(plan, full_receipt, "verify-full", "Full-stage receipt (fullReceipt)")
    want = {"from": snapshot["studioOrigin"], "to": f"https://{full.get('apiFqdn')}"}
    if any({k: e["detail"].get(k) for k in ("from", "to")} != want for e in switches):
        raise Refused("The journaled Studio switch is not from the old origin to the verified window API")
    last = switches[-1]
    frm, to = want["from"], want["to"]
    if last["phase"] == "done" and last.get("outcome") == "ok":
        return {to}
    return {frm, to}


def verify_restore(plan, snapshot_bytes, capture):
    plan = _load_plan(plan)
    snapshot, jobs = _snapshot(plan, snapshot_bytes)
    stage = _cap(capture, "stage")
    if stage not in RESTORE_STAGES:
        raise Refused(f"Restore stage must be one of {', '.join(RESTORE_STAGES)}")
    observed = _cap(capture, "observedAtUtc")
    at = _utc(observed, "observedAtUtc")
    now = _project(plan, _cap(capture, "readback"))
    _shared_equal(snapshot, now, with_sku=stage == "acr-sku-restored")
    out = {"result": "PASS", "check": f"restore ({stage})", "observedAtUtc": observed}
    journal, _, _ = _journal(plan, _cap(capture, "journal"))
    if stage == "public-restored":
        return out  # H3: independent of the quiesce outcome; always safe to revert
    if stage == "old-path-proven":
        # R3-02: old intake reopened only after the gate, and nothing but old-path work since.
        _receipt(plan, _cap(capture, "publicReceipt"), "restore (public-restored)", "Public-restore receipt")
        gate = _receipt(plan, _cap(capture, "gateReceipt"), "old-intake-gate", "Old-intake gate receipt")
        since, open_intent = _journal_since(plan, capture, gate)
        gate_at0 = _utc(gate.get("gateAtUtc"), "gateAtUtc")
        # R4-02: the gate is journaled right after the head it saw, before any reopen, and every reopen
        # since then succeeded. A failed or unknown reopen needs a re-fence and a new gate (D87 Q2).
        if not since or since[0]["kind"] != "old-intake-gate" or \
                since[0]["detail"].get("gateReceiptSha256") != canonical_sha(gate):
            raise Refused("The gate receipt is not journaled immediately after the head it was taken on (R4-02)")
        if any(e["kind"] == "old-intake-gate" for e in since[1:]):
            raise Refused("This gate was superseded by a newer gate (R4-02)")
        if since[0]["at"] < gate_at0:
            raise Refused("The gate record precedes the gate's own observation (R6-04)")
        if open_intent or any(e["kind"] not in ("old-reopen", "reconcile", "old-route-verified", "old-path-proof")
                              for e in since[1:]):
            raise Refused("Since the gate the journal shows other work or a mutation in flight (R4-02)")
        # Round 9 (ChatGPT's answer): every reopen since the gate carries this gate's digest (pre-dispatch ran on it)
        # and targets the old API or an old job.
        old = {_k(plan["protected"]["oldApi"])} | {_k(j) for j in plan["rollback"]["oldJobs"]}
        if any(e["kind"] == "old-reopen" and e["phase"] == "intent" and
               (e["detail"].get("authorizationSha256") != canonical_sha(gate) or _k(e["detail"]["target"]) not in old)
               for e in since):
            raise Refused("A reopen since the gate was not authorized by this gate or targets something other than"
                          " the old route (R8-02)")
        reopens = [e for e in since if e["kind"] == "old-reopen" and e["phase"] == "done"]
        if any(e.get("outcome") != "ok" for e in reopens):
            raise Refused("A reopen since the gate did not succeed: re-fence and take a new gate (R4-02, D87 Q2)")
        if _unresolved(journal):
            raise Refused("An attempt with an unknown outcome is not reconciled (R5-01)")
        verified = [e for e in since if e["kind"] == "old-route-verified"]
        if not reopens and not verified:
            # R5-02 (D100 Q2): after a fresh gate, an old route that is already restored is proven read-only: the
            # runner journals `old-route-verified` naming the digest of its fresh per-target reads, instead of
            # sending a redundant reopen. This read-back must also equal the snapshot (checked below).
            raise Refused("Since the gate there is neither a completed reopen nor an old-route-verified record"
                          " (R4-02, R5-02)")
        proofs = [e for e in since if e["kind"] == "old-path-proof"]
        if not proofs or since[-1] is not proofs[-1] or \
                proofs[-1]["detail"].get("rowsSha256") != canonical_sha(_cap(capture, "oldPathProof")):
            raise Refused("The latest old-path proof must be journaled last, naming these rows (R4-04)")
        reopened_at = max([e["at"] for e in reopens + verified] or [gate_at0])
        proof_at = proofs[-1]["at"]
        _old_path_equal(snapshot, jobs, now)
        # R3-10: structured proof against the old host, after the gate.
        gate_at = _utc(gate.get("gateAtUtc"), "gateAtUtc")
        host = snapshot["studioOrigin"].split("://", 1)[1]
        route_on = snapshot["oldApi"]["routeFlags"]["ENABLE_VIDEO_DOWNLOADS"] == "true"
        rows = {}
        for row in _cap(capture, "oldPathProof") or []:
            row = row if isinstance(row, dict) else {}
            if row.get("op") in rows:
                raise Refused(f"Old-path proof {row.get('op')} appears twice")
            rows[row.get("op")] = row
        if set(rows) != set(OLD_PATH_OPS):
            raise Refused(f"Old-path proof must cover exactly {', '.join(OLD_PATH_OPS)}")
        for op, row in rows.items():
            if row.get("outcome") == "n/a-route-off" and op == "ownerBlobRead" and not route_on:
                continue
            if row.get("outcome") != "ok" or row.get("httpStatus") != 200 or row.get("host") != host or \
                    not isinstance(row.get("fixture"), str) or not row["fixture"] or \
                    not max(gate_at, reopened_at) < _utc(row.get("atUtc"), f"old-path {op} atUtc") <= proof_at or \
                    proof_at > at:
                raise Refused(f"Old path operation not proven: {op}")
        _old_route_running(now)
        # R3-01: Studio still points where the journal says it may, and was not restored yet.
        if any(e["kind"] == "studio-restore" for e in journal):
            raise Refused("Studio was restored before the old path was proven (H3)")
        if now["studioOrigin"] not in _studio_expected(plan, snapshot, journal, capture.get("fullReceipt")):
            raise Refused("Studio was switched before the old path was proven (H3)")
        out["provenAtUtc"] = observed
        # Round-10 pre-review H1: the Studio restore's pre-dispatch binds to this receipt's journal head.
        out["journalSeq"], out["journalHeadSha256"] = _head(plan, journal)
        return out
    if stage == "studio-restored":
        prior = _receipt(plan, _cap(capture, "oldPathReceipt"), "restore (old-path-proven)", "Old-path receipt")
        restores = [e for e in journal if e["kind"] == "studio-restore"]
        if restores and restores[0]["at"] <= _utc(prior.get("observedAtUtc"), "old-path observedAtUtc"):
            raise Refused("Studio was restored before the old path was proven (H3)")
        # R4-04: bound to the journal: the proof record, then a completed Studio restore, then this read.
        proof = [e["seq"] for e in journal if e["kind"] == "old-path-proof"]
        # Round 10 (R9-02): a partial Studio restore recovers by retrying under the same proof; the last attempt
        # must have taken effect (done ok, or reconciled observed: applied).
        done = [e for e in restores if e["phase"] == "done"]
        if done and done[-1].get("outcome") == "unknown" and \
                _attempt_failed(journal, done[-1]["detail"]["attemptId"]) is False:
            done[-1] = dict(done[-1], outcome="ok")
        _old_route_running(now)  # round 11: verify the old route again after the switch
        if not proof or not done or done[-1].get("outcome") != "ok" or done[-1]["seq"] < proof[-1] or \
                at <= max(e["at"] for e in journal if e["seq"] >= done[-1]["seq"]):
            raise Refused("Studio restore is not journaled as completed after the old-path proof (R4-04)")
        # Round-6 pre-review H-2: nothing but the Studio restore (and reconciles) since the old-path proof, and
        # nothing in flight or unresolved.
        _, _, in_flight = _journal(plan, _cap(capture, "journal"))
        if in_flight or _unresolved(journal) or \
                any(e["kind"] not in ("studio-restore", "reconcile") for e in journal if e["seq"] > proof[-1]):
            raise Refused("Since the old-path proof the journal shows other work, a mutation in flight or an"
                          " unresolved attempt (H-2)")
    else:
        prior = _receipt(plan, _cap(capture, "studioReceipt"), "restore (studio-restored)", "Studio-restore receipt")
        # R4-09: the ACR downgrade follows the teardown it belongs to: the group delete and the ACR restore
        # are journaled as completed after the teardown-ready head, and no private endpoint is left.
        teardown = _receipt(plan, _cap(capture, "teardownReceipt"), "teardown-ready", "Teardown-ready receipt")
        since, open_intent = _journal_since(plan, capture, teardown)
        # Round-5 pre-review: the group's absence is proven by a fresh read (it may have been deleted before a
        # restarted teardown-ready, or never created); the ACR restore is journaled ok or reconciled terminal.
        # D126: the window group stays; the registry's own private endpoint must read gone.
        ep = _readback(_cap(capture, "registryEndpointReadback"), "registry endpoint")
        if ep["httpStatus"] != 404 or ep["errorCode"] not in ("ResourceNotFound", "ResourceGroupNotFound"):
            raise Refused("ACR restore needs a fresh read showing the registry's private endpoint gone (R4-09, D126)")
        acr = [e for e in journal if e["kind"] == "acr-restore" and e["phase"] == "done"]
        acr_ok = bool(acr) and (acr[-1].get("outcome") == "ok" or any(
            e["kind"] == "reconcile" and e["detail"].get("disposition") == "terminal" and
            e["detail"].get("attemptId") == acr[-1]["detail"].get("attemptId") for e in journal))
        if open_intent or _unresolved(journal) or not acr_ok or \
                any(e["kind"] == "acr-premium" and e["seq"] > acr[-1]["seq"] for e in journal):
            raise Refused("ACR restore must be journaled as completed, with nothing in flight (R4-09)")
        registry = _cap(_cap(capture, "readback"), "registry")
        conns = registry.get("properties", {}).get("privateEndpointConnections") if isinstance(registry, dict) else None
        if conns != []:
            raise Refused("The registry still lists private endpoint connections (R4-09)")
    if at <= _utc(prior.get("observedAtUtc"), "prior stage observedAtUtc"):
        raise Refused("This restore read-back is not later than the stage it follows")
    _old_path_equal(snapshot, jobs, now)
    if now.get("studioOrigin") != snapshot["studioOrigin"]:
        raise Refused("Studio origin is not back to the snapshot")
    out["journalSeq"], out["journalHeadSha256"] = _head(plan, journal)  # R4-03: teardown binds to it
    return out


# ---------------------------------------------------------------- teardown (H2, M5, M6)
def _deployments(plan, capture, group_owned, unknown):
    """R3-03: every deployment that could still be changing the window must be finished. The window
    group's complete deployment listing may hold only the pinned network, api, worker and probe
    deployments, each terminal; the pinned roles deployment in rg-textvideo-dev is terminal or absent.
    Returns {deploymentId: provisioningState} for the window group, or None when the group is not owned
    and present (a gone group's deployment history is gone with it, so it proves nothing)."""
    out = {}
    roles = _readback(_cap(capture, "rolesDeployment"), "roles deployment")
    if roles["httpStatus"] == 200:
        try:
            state = _get(roles["body"], plan["deployments"]["roles"], "Microsoft.Resources/deployments",
                         "roles deployment").get("provisioningState")
            if state not in TERMINAL_DEPLOYMENT:
                unknown.append(f"roles deployment is still {state} (R3-03)")
        except Refused as exc:
            unknown.append(f"roles deployment: {exc}")
    elif not (roles["httpStatus"] == 404 and roles["errorCode"] == "DeploymentNotFound"):
        unknown.append("roles deployment state unknown")
    if not group_owned:
        return None
    listing = _readback(_cap(capture, "windowDeployments"), "window deployments")
    body = listing["body"] if isinstance(listing["body"], dict) else {}
    if listing["httpStatus"] != 200 or not isinstance(body.get("value"), list) or body.get("nextLink"):
        unknown.append("window deployment listing missing or incomplete (R3-03)")
        return None
    # Round 10 (R9-03): the listing is the raw response of the exact unfiltered list URL, and that response is
    # its last page (no nextLink, checked above); a filtered, scoped or partial query is unknown.
    url = listing_url = capture.get("windowDeploymentsRequestUrl")
    try:
        parsed = urllib.parse.urlsplit(url if isinstance(url, str) else "")
        params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        ok = f"{parsed.scheme}://{parsed.netloc}{urllib.parse.unquote(parsed.path)}".lower() == \
            f"{ARM}{plan['windowGroup']}/providers/Microsoft.Resources/deployments".lower() and \
            [k for k, _ in params] == ["api-version"] and not parsed.fragment
    except ValueError:
        ok = False
    if not ok:
        unknown.append(f"window deployment listing is not the unfiltered list of the window group: {listing_url} (R9-03)")
        return None
    allowed = {_k(plan["deployments"][n]) for n in ("network", "api", "worker", "probe")}
    for rid, item in _list_by_id(body["value"], "window deployments").items():
        try:
            if rid not in allowed:
                raise Refused(f"unpinned deployment {rid}")
            state = _get(item, rid, "Microsoft.Resources/deployments").get("provisioningState")
            if state not in TERMINAL_DEPLOYMENT:
                raise Refused(f"deployment {rid} is still {state} (R3-03)")
            out[rid] = state
        except Refused as exc:
            unknown.append(str(exc))
            return None
    return out


def _never_created(plan, capture, who, deployments, journal, group_absent):
    """M5 / R3-05: an absent identity with no persisted principal is "never created" only when
    - the journal shows the window group was never created (the run stopped before it), or
    - the group's terminal deployments are none at all, or only the pinned network deployment, whose
      complete operation list (each row bound by ID and type, unique, with a provisioning operation and a
      typed target) never targets this identity."""
    kinds = {e["kind"] for e in journal}
    if group_absent and not kinds & set(DEPLOYMENT_KINDS):
        # Round-5 pre-review: the identities are created only by an apply; a gone group with no apply ever
        # journaled (group-create failed, never sent, or created and deleted) never held them.
        return True
    if "group-create" not in kinds:
        # pre-review M5: an owned group contradicts a journal that never created it; R4-06: so does a journal
        # that records any apply. Missing history is not affirmative evidence.
        return group_absent and not kinds & set(DEPLOYMENT_KINDS)
    if deployments is None:
        return False
    if not deployments:
        return not kinds & {"network-apply", "apps-apply"}  # an emptied history contradicting the journal
    network = _k(plan["deployments"]["network"])
    if set(deployments) != {network} or "apps-apply" in kinds:
        return False
    entry = capture.get("networkDeploymentOperations")
    if entry is None:
        return False
    entry = _readback(entry, "network deployment operations")
    ops = entry["body"] if isinstance(entry["body"], dict) else {}
    if entry["httpStatus"] != 200 or not isinstance(ops.get("value"), list) or ops.get("nextLink"):
        return False
    target = _k(plan["top"]["apiIdentity" if who == "api" else "workerIdentity"])
    try:
        for rid, op in _list_by_id(ops["value"], "network deployment operations").items():
            if not rid.startswith(network + "/operations/"):
                return False
            p = _get(op, rid, "operation")
            tr = p.get("targetResource")
            if not isinstance(p.get("provisioningOperation"), str) or not isinstance(tr, dict) or \
                    not isinstance(tr.get("resourceType"), str) or not isinstance(tr.get("id"), str):
                return False
            if _k(tr["id"]) == target:
                return False
    except Refused:
        return False
    return True


def _identity_status(plan, capture, ids, group_owned, group_absent, deployments, journal, unknown):
    """{who: principal GUID | "never-created" | None (unknown)}. A persisted record fills in an absent
    identity; a GET that disagrees with the record is unknown (M5)."""
    record = capture.get("principalRecord")
    persisted = {"api": None, "worker": None}
    if record is not None:
        r = _receipt(plan, record, ("verify-network", "verify-roles", "verify-full", "teardown-ready"),
                     "Principal record")
        values = r.get("identityStatus") if r["check"] == "teardown-ready" else r.get("principals")
        if not isinstance(values, dict) or set(values) != {"api", "worker"} or \
                not all(v == "never-created" or (isinstance(v, str) and GUID_RE.match(v)) for v in values.values()):
            raise Refused("Principal record lacks both window identities")
        persisted = dict(values)
    status = {}
    for who in ("api", "worker"):
        state, pid = ids[who]["state"], ids[who]["principal"]
        status[who] = None
        if state == "owned":
            if persisted[who] in (None, pid):
                status[who] = pid
            else:
                unknown.append(f"identity {who}: principal differs from the persisted record")
        elif state == "absent":
            if persisted[who]:
                status[who] = persisted[who]
            elif (group_owned or group_absent) and _never_created(plan, capture, who, deployments, journal, group_absent):
                status[who] = "never-created"
            else:
                unknown.append(f"identity {who}: absent, and neither its principal nor its absence is proven")
        else:
            unknown.append(f"identity {who}: state unknown")
    return status


def _classify_outside(plan, rid, entry, code, kind, principals):
    """absent | owned | held | unknown. Held: the run's table, which Azure can't tell from a replacement
    (D73), and a readable container or queue whose ownership marker is incomplete (D87 Q3)."""
    entry = _readback(entry, rid)
    if entry["httpStatus"] == 404:
        if kind == "grant":
            return "absent" if entry["errorCode"] in GRANT_GONE else "unknown"
        return "absent" if entry["errorCode"] == code else "unknown"
    if entry["httpStatus"] != 200:
        return "unknown"
    try:
        if kind == "grant":
            grant = next(g for g in plan["grants"].values() if _k(g["id"]) == rid)
            return "owned" if _grant_owned(plan, grant, entry["body"], principals) else "unknown"
        p = _get(entry["body"], rid, kind)
    except Refused:
        return "unknown"
    if kind in ("container", "queue"):
        # R4-03: owned only with the full ownership marker (release, run, window end). Readable but not
        # provably this run's: held for Scott's explicit decision, never deleted (D87 Q3).
        try:
            _owned_tags(p.get("metadata"), plan, rid)
            return "owned"
        except Refused:
            return "held"
    named = isinstance(p.get("tableName"), str) and p["tableName"].lower() == rid.rsplit("/", 1)[-1]
    return "held" if named else "unknown"


def _codes(plan, pre_receipt):
    """Not-found codes pinned at preflight; every outside target must have one."""
    _receipt(plan, pre_receipt, "preflight", "Preflight receipt")
    codes = pre_receipt.get("notFoundCodes")
    outside = [g["id"] for g in plan["grants"].values()] + list(plan["dataScopes"].values())
    if not isinstance(codes, dict) or {_k(x) for x in codes} != {_k(x) for x in outside} \
            or any(c not in NOT_FOUND for c in codes.values()):
        raise Refused("Preflight receipt lacks a pinned not-found code for some outside target")
    return {_k(k): v for k, v in codes.items()}


def teardown_ready(plan, pre_receipt, restore_receipt, capture):
    """Capture: journal, windowGroupReadback, platformGroupReadback, rolesDeployment, windowDeployments
    (while the group exists), identities, groupResources, nics, children, outsideReadback,
    principalInventory; optional principalRecord, networkDeploymentOperations."""
    plan = _load_plan(plan)
    codes = _codes(plan, pre_receipt)
    restore = _receipt(plan, restore_receipt, "restore (studio-restored)", "Restore receipt")  # H3
    _journal_since(plan, capture, restore)  # R4-03: the restore is in this journal, unchanged since
    journal, head, open_intent = _journal(plan, _cap(capture, "journal"))
    if not any(e["kind"] == "studio-restore" and e["phase"] == "done" and e.get("outcome") == "ok" and
               e["seq"] <= restore["journalSeq"] for e in journal):
        raise Refused("The studio-restored receipt is not backed by a completed Studio restore in this journal (R4-03)")
    unknown, owned, absent, held = [], [], [], []
    if _unresolved(journal):
        unknown.append("a dispatch with an unknown outcome is not reconciled (R4-01)")
    if open_intent:
        unknown.append(f"a journaled mutation is still in flight: {sorted(open_intent)[0]} (R3-03)")
    # The window group, bound by ID and type (M6).
    group = _readback(_cap(capture, "windowGroupReadback"), "window group")
    group_owned = group_absent = False
    if group["httpStatus"] == 404 and group["errorCode"] == "ResourceGroupNotFound":
        group_absent = True
        absent.append(plan["windowGroup"])
    else:
        try:
            if group["httpStatus"] != 200:
                raise Refused("status")
            _get(group["body"], plan["windowGroup"], "group", "window group")
            _owned_tags(group["body"].get("tags"), plan, "window group")
            group_owned = True
            owned.append(plan["windowGroup"])
        except Refused:
            unknown.append(plan["windowGroup"])
    # The platform group: absent, or exactly this group, managed by this run's environment.
    platform = _readback(_cap(capture, "platformGroupReadback"), "platform group")
    if not (platform["httpStatus"] == 404 and platform["errorCode"] == "ResourceGroupNotFound"):
        try:
            if platform["httpStatus"] != 200 or not group_owned:
                raise Refused("status")
            _get(platform["body"], plan["platformGroup"], "group", "platform group")
            if _k(platform["body"].get("managedBy") or "") != _k(plan["top"]["environment"]):
                raise Refused("managedBy")
        except Refused:
            unknown.append(plan["platformGroup"])
    # R3-03: nothing may still be applying.
    deployments = _deployments(plan, capture, group_owned, unknown)
    # Identities and persisted principals (M5, R3-05).
    ids = _window_identities(plan, capture, group_absent=group_absent, require_owned=False)
    status = _identity_status(plan, capture, ids, group_owned, group_absent, deployments, journal, unknown)
    principals = {w: v for w, v in status.items() if v and v != "never-created"}
    # The group listing, consistent both ways with every exact read and per-parent listing (H2, R3-03).
    listed = _list_by_id(_cap(capture, "groupResources"), "window resources")
    # R7-03: the group listing and every child listing used for the cascading delete carry complete page chains.
    paging = _cap(capture, "listingPages")
    if not isinstance(paging, dict):
        raise Refused("listingPages must map each listing to its page chain (R7-03)")
    try:
        if group_absent:  # a 404 group has no listing pages; its listing must be empty (checked below)
            pass
        else:
            _bound_chain(paging.get("groupResources"), f"{ARM}{plan['windowGroup']}/resources",
                         _cap(capture, "groupResources"), "group listing")
    except Refused as exc:
        unknown.append(str(exc))
    if group_absent and listed:
        unknown.append("resources listed in an absent group")
    if group_owned:
        allowed = {_k(x) for x in plan["postApplyWindow"]["full"]} | {_k(plan["probeJob"])} | \
            {_k(x) for x in plan["links"].values()}
        nic_owner = {_k(plan["nics"][g]): plan["endpoints"][g] for g in ENDPOINT_GROUPS}
        nics = _by_id(capture.get("nics") or {}, "nics")
        for rid, item in listed.items():
            try:
                if rid not in allowed:
                    raise Refused("unplanned")
                if rid in nic_owner:
                    nic = _get(nics.get(rid), rid, "nic")
                    if _k(((nic.get("privateEndpoint") or {}).get("id")) or "") != _k(nic_owner[rid]):
                        raise Refused("owner")
                else:
                    _owned_tags(item.get("tags"), plan, rid)
            except Refused:
                unknown.append(rid)
        for who, key in (("api", "apiIdentity"), ("worker", "workerIdentity")):
            if (ids[who]["state"] == "owned") != (_k(plan["top"][key]) in listed):
                unknown.append(f"identity {who}: exact read and group listing disagree")
    # R5-03 (D100 Q3): the group delete removes every member, so every NIC read, listing entry and endpoint
    # NIC reference must agree both ways; anything unresolved holds the group (any unknown refuses below).
    nic_reads = _by_id(capture.get("nics") or {}, "nics")
    planned_nics = {_k(plan["nics"][g]): g for g in ENDPOINT_GROUPS}
    for rid in nic_reads:
        if rid not in planned_nics:
            unknown.append(f"an exact NIC read names an unplanned NIC: {rid} (R5-03)")
        elif rid not in listed:
            unknown.append(f"NIC {rid}: exact read present but not in the group listing (R5-03)")
    parents = _by_id((_cap(capture, "children") or {}).get("parents") or {}, "child parents")
    present_endpoints = []
    for g in ENDPOINT_GROUPS:
        entry = parents.get(_k(plan["endpoints"][g]))
        if entry is None or (entry.get("httpStatus") if isinstance(entry, dict) else None) != 200:
            continue
        present_endpoints.append(plan["endpoints"][g])
        body = entry.get("body") if isinstance(entry.get("body"), dict) else {}
        refs = [_k((n or {}).get("id") or "") for n in (body.get("properties") or {}).get("networkInterfaces") or []]
        if refs != [_k(plan["nics"][g])]:
            unknown.append(f"endpoint {g}: its NIC references are not exactly the planned NIC (R5-03)")
        # R6-03 (Scott: the receipt lists the full deletion set): the referenced NIC must also be read exactly and
        # be in the group listing; a member the checker never saw holds the group.
        for ref in refs:
            if ref not in nic_reads or ref not in listed:
                unknown.append(f"endpoint {g}: referenced NIC {ref} is missing from the NIC reads or the listing"
                               " (R6-03)")
    _, child_unknown, present, children = _children(plan, _cap(capture, "children"), group_absent, strict=False)
    unknown.extend(child_unknown)
    child_lists = _cap(capture, "children")
    for key in ("subnets", "links", "recordSets", "zoneGroups"):
        for prid, items in (child_lists.get(key) or {}).items():
            try:
                _bound_chain((paging.get(key) or {}).get(prid) or (paging.get(key) or {}).get(_k(prid)),
                             f"{ARM}{prid}/{LIST_SEGMENT[key]}", items, f"{key} of {prid}")
            except Refused as exc:
                unknown.append(str(exc))
    for prid in _parents(plan):
        if (prid in present) != (prid in listed):
            unknown.append(f"parent {prid}: exact read and group listing disagree")
    for link in (_k(x) for x in plan["links"].values()):
        if (link in listed) != (link in children):
            unknown.append(f"link {link}: group listing and its zone's link listing disagree (R3-03)")
    # Outside targets: grants and data scopes, each by exact ID, read immediately before deletion.
    outside = _by_id(_cap(capture, "outsideReadback"), "outside read-back")
    kinds = {_k(g["id"]): "grant" for g in plan["grants"].values()}
    kinds.update({_k(v): k for k, v in plan["dataScopes"].items()})
    if set(outside) != set(kinds):
        raise Refused("Outside read-back must cover exactly the planned grants and data scopes")
    for rid, kind in kinds.items():
        state = _classify_outside(plan, rid, outside[rid], codes[rid], kind, principals)
        {"owned": owned, "absent": absent, "unknown": unknown, "held": held}[state].append(rid)
    # Each principal's inventory must EQUAL its owned grants (H2).
    owned_keys = {_k(x) for x in owned}
    absent_keys = {_k(x) for x in absent}
    inventory = _cap(capture, "principalInventory")
    for who in ("api", "worker"):
        mine = {_k(g["id"]) for g in plan["grants"].values() if g["who"] == who}
        if status[who] in (None, "never-created"):
            if mine - absent_keys:
                unknown.append(f"{who}: grants may exist but the principal is unknown")
            continue
        got = _inventory(_need(inventory, who, "principal inventory"), status[who], f"inventory {who}")
        for extra in sorted(got - (mine & owned_keys)):
            unknown.append(f"unplanned grant held by {who}: {extra}")
        for missing in sorted((mine & owned_keys) - got):
            unknown.append(f"owned grant missing from {who}'s inventory: {missing}")
    if unknown:
        reasons = sorted(set(unknown), key=lambda x: (x.startswith("/"), x))  # explanations before bare IDs
        raise Refused(f"HOLD, delete nothing. {len(reasons)} unknown: {reasons[:5]}")
    # D126: window one deletes per resource only: the owned grants, the owned container and queue, and the
    # window's private endpoints (each re-proven at dispatch, with its children). The window group and
    # everything else in it are kept and recorded for a later, separately reviewed step.
    # Owner decision (16:27 MT, after round 10): window one deletes NOTHING. Every owned or held window
    # resource is kept and listed for a later, separately reviewed cleanup; ACR stays Premium until then.
    # D130: temporary role grants are still removed by exact ID (a grant removal, not a resource delete).
    kept = [plan["dataScopes"][k] for k in ("container", "queue") if _k(plan["dataScopes"][k]) in owned_keys] + \
        (present_endpoints if group_owned else [])
    order = [g["id"] for g in plan["grants"].values() if _k(g["id"]) in owned_keys]
    return {"result": "PASS", "check": "teardown-ready", "deleteInOrder": order, "identityStatus": status,
            "heldForOwner": sorted(held), "order": plan["teardownOrder"],
            # D126: with the group gone (never created, or removed before this run's teardown), its endpoints are too.
            "alreadyAbsent": sorted(absent_keys | ({_k(plan["endpoints"][g]) for g in ENDPOINT_GROUPS}
                                                   if group_absent else set())),
            "journalSeq": journal[-1]["seq"] if journal else 0, "journalHeadSha256": head,
            "groupMembersReconciled": sorted(listed) if group_owned else [],
            "deletionSet": [_k(x) for x in order],
            "keptForLater": kept + sorted(held) + ([plan["windowGroup"]] if not group_absent else []),
            "cascadingMembers": []}


def verify_gone(plan, pre_receipt, teardown_receipt, capture):
    """Capture: observedAtUtc, journal, groups, windowGroupReadback, platformGroupReadback, identities,
    outsideReadback, principalInventory, connections, protectedInventory, watchers. Identity status comes
    from this run's teardown-ready PASS. D73: the run's table is absent, or kept by Scott's journaled
    decision."""
    plan = _load_plan(plan)
    codes = _codes(plan, pre_receipt)
    teardown = _receipt(plan, teardown_receipt, "teardown-ready", "Teardown receipt")
    status = teardown.get("identityStatus") or {}
    if set(status) != {"api", "worker"} or not all(v == "never-created" or (isinstance(v, str) and GUID_RE.match(v))
                                                   for v in status.values()):
        raise Refused("teardown-ready receipt lacks both identities' status")
    observed = _cap(capture, "observedAtUtc")
    _utc(observed, "observedAtUtc")
    since, open_intent = _journal_since(plan, capture, teardown)  # R4-09: the same teardown lineage
    full, _, _ = _journal(plan, _cap(capture, "journal"))
    if open_intent or _unresolved(full):
        raise Refused("A journaled mutation is still in flight or an attempt is unresolved (R5-07)")
    # Round-8 pre-review M-1: every delete journaled since the teardown head was one it authorized.
    allowed = {_k(x) for x in (teardown.get("deleteInOrder") or []) + (teardown.get("alreadyAbsent") or [])}
    barred = {_k(x) for x in teardown.get("heldForOwner") or []} | \
        {_k(x) for x in protected_ids(plan["subscriptionId"]).values()}
    for e in since:
        t = _k(e["detail"].get("target") or "")
        if e["kind"] in DESTRUCTIVE and e["phase"] == "intent" and (t not in allowed or t in barred):
            raise Refused(f"Journal entry {e['seq']} deletes {t}, which the teardown receipt did not authorize (R7-01)")
    groups = {_k(_check_id(g.get("id") if isinstance(g, dict) else None, "group")) for g in _cap(capture, "groups")}
    if _k(plan["protected"]["sharedGroup"]) not in groups:
        raise Refused("rg-textvideo-dev missing after teardown")
    # D130: everything the window created stays for A18.7 except the temporary role grants, which must read
    # back gone by exact ID; the kept list is the teardown receipt's keptForLater.
    outside = _by_id(_cap(capture, "outsideReadback"), "outside read-back")
    planned = {_k(g["id"]): "grant" for g in plan["grants"].values()}
    planned.update({_k(v): "data" for v in plan["dataScopes"].values()})
    if set(outside) != set(planned):
        raise Refused("Outside read-back must cover exactly the planned grants and data scopes")
    held = {_k(x) for x in teardown.get("heldForOwner") or []}
    scope_kind = {_k(v): k for k, v in plan["dataScopes"].items()}
    kept = []
    for rid, kind in planned.items():
        entry = _readback(outside[rid], rid)
        if kind == "data":  # D130: data scopes are kept (or held) for A18.7
            continue
        if rid in held and entry["httpStatus"] == 200:
            # D73 / D87 Q3 / R4-09: a held resource may remain only by Scott's keep decision, journaled after
            # the teardown-ready head, for this exact ID, and the read-back is that resource's type.
            decision = [e for e in since if e["kind"] == "owner-table-decision" and
                        _k(str(e["detail"].get("resourceId") or "")) == rid]
            if not decision or decision[-1]["detail"].get("decision") != "keep":
                raise Refused(f"A held resource still exists without Scott's journaled keep decision: {rid} (D73)")
            try:
                _get(entry["body"], rid, scope_kind[rid])
            except Refused:
                raise Refused(f"The read-back for the held resource is not that resource: {rid} (R4-09)") from None
            kept.append(rid)
            continue
        ok = entry["errorCode"] in GRANT_GONE if kind == "grant" else entry["errorCode"] == codes[rid]
        if entry["httpStatus"] != 404 or not ok:
            raise Refused(f"Not confirmed absent with an exact not-found code: {rid}")
    after = _cap(capture, "principalInventory")
    for who in ("api", "worker"):
        if status[who] != "never-created" and \
                _inventory(_need(after, who, "principal inventory"), status[who], f"inventory {who}"):
            raise Refused(f"An assignment for the {who} identity remains (D130: every grant is removed)")
    _verify_connections(plan, _cap(capture, "connections"), expect_window=True,  # D130: endpoints are kept
                        kept={_k(x) for x in teardown.get("keptForLater") or []})
    now = {_k(_check_id(x, "protected inventory")) for x in _cap(capture, "protectedInventory")}
    for name, rid in plan["protected"].items():
        if name != "sharedGroup" and _k(rid) not in now:
            raise Refused(f"Protected resource missing after teardown ({name}): {rid}")
    for rid in plan["rollback"]["oldJobs"]:
        if _k(rid) not in now:
            raise Refused(f"Rollback target missing after teardown: {rid}")
    watchers = sorted(_k(_check_id(w.get("id") if isinstance(w, dict) else None, "watcher"))
                      for w in _cap(capture, "watchers")
                      if isinstance(w, dict) and (w.get("location") or "").lower() == LOCATION)
    created = sorted(set(watchers) - set(pre_receipt.get("watcherIds") or []))
    return {"result": "PASS", "check": "verify-gone", "observedAtUtc": observed,
            "networkWatchersCreatedDuringWindow": created, "keptByOwner": kept,
            "keptForLater": teardown.get("keptForLater") or [],
            "identitiesNeverCreated": sorted(k for k, v in status.items() if v == "never-created"),
            "next": "evidence check 3, then complete"}


def complete(plan, restore, gone, evidence):
    """R3-10: the final ACR restore, verify-gone and evidence check 3 are this run's, in that order, and
    the evidence receipt names the verify-gone receipt it followed by canonical digest.
    D130: window one keeps ACR Premium; the restore receipt is studio-restored."""
    plan = _load_plan(plan)
    # D130: window one keeps ACR Premium, so the final restore receipt is studio-restored.
    r = _receipt(plan, restore, "restore (studio-restored)", "restore receipt")
    g = _receipt(plan, gone, "verify-gone", "verify-gone receipt")
    if not isinstance(evidence, dict) or evidence.get("result") != "PASS" or evidence.get("runId") != plan["runId"] \
            or evidence.get("manifestSha256") != EVIDENCE_MANIFEST \
            or evidence.get("filesMatched") != 68 or evidence.get("stage") != "after-teardown":
        raise Refused("Evidence check 3 is not a full, matching post-window read for this run")
    if evidence.get("afterReceiptSha256") != canonical_sha(gone):
        raise Refused("Evidence check 3 does not name the verify-gone receipt it followed (R3-10)")
    if not (_utc(r.get("observedAtUtc"), "restore observedAtUtc") < _utc(g.get("observedAtUtc"), "gone observedAtUtc")
            < _utc(evidence.get("observedAtUtc"), "evidence observedAtUtc")):
        raise Refused("The final restore, verify-gone and evidence check 3 are out of order (R3-10)")
    return {"result": "PASS", "check": "complete", "clear": "CLEANUP-PENDING.txt"}


# ---------------------------------------------------------------- CLI
class Input:
    """One file, read once: the digest and the parsed value come from the same bytes."""

    def __init__(self, path):
        with open(path, "rb") as handle:
            self.raw = handle.read()
        self.sha = hashlib.sha256(self.raw).hexdigest()

    def json(self):
        return strict_json(self.raw)


def _nested_receipts(value, path):
    """Every receipt-shaped object (a dict holding both result and check) anywhere inside a value."""
    if isinstance(value, dict):
        if "result" in value and "check" in value:
            yield path, value
        for key, item in value.items():
            yield from _nested_receipts(item, f"{path}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from _nested_receipts(item, f"{path}[{i}]")


def _launch_rejected(plan, aid, src, known_op=None):
    """Round 10 (R9-04): ARM rejected this exact start (Failed), so no execution was created: the activity-log
    event names this attempt's client request ID, the planned probe job and the start action."""
    ev = src.get("activityLogEvent")
    return isinstance(ev, dict) and ev.get("clientRequestId") == aid and \
        _k(str(ev.get("resourceId") or "")) == _k(plan["probeJob"]) and \
        str(ev.get("operationName") or "").lower() == "microsoft.app/jobs/start/action" and \
        ev.get("status") == "Failed" and src.get("activityLogSha256") == canonical_sha(ev) and \
        (known_op is None or ev.get("operationId") == known_op)


def _attempt_failed(journal, aid):
    """True: the attempt provably did not take effect (done failed, or reconciled not-sent or with a Failed or
    Canceled event and no execution). False: it took effect (done ok, or terminal with a Succeeded event or a
    terminal operation of its own). None: unknown or still unresolved."""
    out = None
    for e in journal:
        d = e["detail"]
        if d.get("attemptId") != aid or e["phase"] != "done":
            continue
        if e["kind"] == "reconcile":
            if d.get("disposition") == "not-sent":
                out = True
            elif d.get("disposition") == "observed":
                out = d.get("observedState") == "not-applied"
            elif d.get("disposition") == "rejected":
                out = True
            elif d.get("disposition") == "execution-terminal":
                out = False
            elif d.get("operationStatus") in ("Failed", "Canceled") and "executionId" not in d:
                out = True
            elif d.get("operationStatus") == "Succeeded" or "executionId" in d:
                out = False
        elif e.get("outcome") == "ok":
            out = False
        elif e.get("outcome") == "failed":
            out = True
    return out


def _target_state(plan, kind, target, readback, tear, pages=None, fresh=None):
    """owned | held | absent | unknown for a delete target, by the rules teardown-ready applies."""
    try:
        entry = _readback(readback, target)
    except Refused:
        return "unknown"
    if entry["httpStatus"] != 200:
        return "unknown"
    principals = {w: v for w, v in (tear.get("identityStatus") or {}).items() if v and v != "never-created"}
    if kind == "delete-grant":
        # D126: the grant's CURRENT principal, read fresh by exact identity ID, must be this run's identity.
        grant = next((g for g in plan["grants"].values() if _k(g["id"]) == _k(target)), None)
        try:
            ident = _readback((fresh or {}).get("principalRead"), "principal read")
            ip = _get(ident["body"], plan["top"][f"{grant['who']}Identity"], "identity") if ident["httpStatus"] == 200 \
                and grant else None
        except (Refused, KeyError, TypeError):
            ip = None
        if not ip or (ip.get("principalId") or "").lower() != principals.get(grant["who"]):
            return "held"
    if kind == "delete-endpoint":
        # D126: an endpoint is this run's if it is a planned endpoint, read now by exact ID, references exactly
        # its planned NIC, and its zone-group children, listed fresh and complete, are exactly its planned one.
        g = next((x for x in ENDPOINT_GROUPS if _k(plan["endpoints"][x]) == _k(target)), None)
        if g is None:
            return "unknown"
        try:
            body = _get(entry["body"], target, "Microsoft.Network/privateEndpoints", "endpoint")
            refs = [_k((n or {}).get("id") or "") for n in body.get("networkInterfaces") or []]
            kids = [{"id": x} for p_ in pages or [] for x in (p_.get("ids") or [])]
            _bound_chain(pages, f"{ARM}{target}/privateDnsZoneGroups", kids, "endpoint zone groups")
        except Refused:
            return "unknown"
        if refs != [_k(plan["nics"][g])] or [_k(x["id"]) for x in kids] != [_k(plan["zoneGroups"][g])]:
            return "held"
        return "owned"
    if kind == "delete-group":
        try:
            if _k(target) != _k(plan["windowGroup"]) or _k(str(entry["body"].get("id") or "")) != _k(target):
                return "unknown"
            _owned_tags(entry["body"].get("tags"), plan, target)
        except Refused:
            return "unknown"
        # Round-9 pre-review M-1: the group's members are re-listed right before the delete (a complete page
        # chain), and every member is one the teardown receipt reconciled.
        try:
            members = [{"id": x} for p in pages or [] for x in (p.get("ids") or [])]
            _bound_chain(pages, f"{ARM}{plan['windowGroup']}/resources", members, "fresh group listing")
        except Refused:
            return "unknown"
        allowed = {_k(x) for x in tear.get("deletionSet") or []}
        return "owned" if all(_k(x["id"]) in allowed for x in members) else "held"
    scopes = {_k(v): k for k, v in plan["dataScopes"].items()}
    scope_kind = scopes.get(_k(target))
    return _classify_outside(plan, _k(target), entry, None, "grant" if kind == "delete-grant" else scope_kind,
                             principals) if (kind == "delete-grant" or scope_kind) else "unknown"


OLD_API_VERSION = "2024-03-01"


def _snapshot_from_capture(plan, capture):
    """Round 11 (R10: BOM): the same byte-level loader as preflight; the capture holds the snapshot text."""
    text = capture.get("snapshot")
    if not isinstance(text, str):
        raise Refused("A rollback dispatch needs the plan's snapshot as capture key snapshot (R9-02)")
    return _snapshot(plan, text.encode("utf-8"))[0]


def _rollback_request(plan, snapshot, kind, target):
    """Round 11 (ChatGPT round-10 Q1, Scott: yes): the exact request the operator or runner sends for a reopen or
    the Studio restore, built from the snapshot. It is sent as-is, never re-typed; pre-dispatch checks the
    intent carries exactly this request."""
    if kind == "studio-restore":
        if target != "studio-origin":
            raise Refused("A Studio restore targets studio-origin (round 11)")
        return {"action": "set-studio-origin", "target": "studio-origin", "body": {"origin": snapshot["studioOrigin"]}}
    if kind != "old-reopen":
        raise Refused(f"No rollback request for {kind}")
    url = f"{ARM}{target}?api-version={OLD_API_VERSION}"
    if _k(target) == _k(plan["protected"]["oldApi"]):
        return {"action": "patch-old-api", "method": "PATCH", "url": url, "target": plan["protected"]["oldApi"],
                "body": {"ingress": snapshot["oldApi"]["ingress"], "routeFlags": snapshot["oldApi"]["routeFlags"]}}
    job = next((j for j in plan["rollback"]["oldJobs"] if _k(j) == _k(target)), None)
    if job is None:
        raise Refused("A reopen may target only the old API or an old job (R8-02)")
    want = next(v for k_, v in snapshot["oldJobs"].items() if _k(k_) == _k(job))
    return {"action": "patch-old-job", "method": "PATCH", "url": f"{ARM}{job}?api-version={OLD_API_VERSION}",
            "target": job, "body": {"trigger": want}}


def rollback_request(plan, snapshot_bytes, capture):
    """CLI stage: print the exact rollback request for {kind, target} (round 11, Q1)."""
    plan = _load_plan(plan)
    snapshot, _ = _snapshot(plan, snapshot_bytes)
    return {"result": "PASS", "check": "rollback-request",
            "request": _rollback_request(plan, snapshot, _cap(capture, "kind"), _cap(capture, "target"))}


def pre_dispatch(plan, capture):
    """Round 7 (ChatGPT round-6 Q1, Scott: ship it): the runner calls this BEFORE every Azure change.
    Capture: journal (as persisted), intent {kind, atUtc, detail} (the entry the runner is about to append).
    The checker computes seq and prevSha256, appends the intent and applies every journal rule (_journal):
    nothing in flight, unique attemptId and exact target, the stop time, the rollback-start phase order, a reopen
    only after a current gate. A forward intent is also refused while any attempt is unresolved. PASS returns the
    exact entry to persist; the runner sends the request only after persisting it."""
    plan = _load_plan(plan)
    journal = _cap(capture, "journal")
    intent = _cap(capture, "intent")
    if not isinstance(intent, dict) or set(intent) != {"kind", "atUtc", "detail"}:
        raise Refused("The proposed intent is exactly {kind, atUtc, detail}")
    entries, head, _ = _journal(plan, journal)
    entry = {"seq": len(entries) + 1, "kind": intent["kind"], "phase": "intent", "atUtc": intent["atUtc"],
             "detail": intent["detail"], "prevSha256": head}
    if intent["kind"] in FORWARD_MUTATIONS and _unresolved(entries):
        raise Refused("Forward work waits until every unknown attempt is reconciled (R6-01)")
    _journal(plan, {"runId": journal["runId"], "entries": list(journal["entries"]) + [entry]})
    at = _utc(intent["atUtc"], "intent atUtc")
    target = _k(str(intent["detail"].get("target") or ""))
    # R7-01 / R7-02 (Scott: the transcript runs these): a reopen or a delete consumes the receipt that authorizes it.
    if intent["kind"] in (DESTRUCTIVE - {"delete-grant"}) | {"acr-restore"}:
        raise Refused("Window one deletes no resource and keeps ACR Premium; cleanup is the later A18.7 step (D130)")
    if intent["kind"] in DESTRUCTIVE:
        if target in {_k(x) for x in protected_ids(plan["subscriptionId"]).values()}:
            raise Refused("A delete may never target a protected shared resource (R7-01)")
        if _unresolved(entries):  # round-8 pre-review M-4
            raise Refused("A delete waits until every unknown attempt is reconciled (R7-01)")
        if any(e["kind"] in DESTRUCTIVE and e["phase"] == "intent" and _k(e["detail"].get("target") or "") == target and
               not _attempt_failed(entries, e["detail"]["attemptId"]) for e in entries):
            raise Refused("That target was already deleted, or a delete of it may have succeeded (R7-01, R8-01)")
        tear = _receipt(plan, capture.get("authorization"), "teardown-ready",
                        "A delete needs its teardown-ready receipt as capture key authorization (R7-01)")
        since, _ = _journal_since(plan, {"journal": journal}, tear)
        if any(e["kind"] not in DESTRUCTIVE | {"reconcile"} for e in since):
            raise Refused("The journal changed since the teardown receipt; take a new one (R7-01)")
        if target not in {_k(x) for x in tear.get("deleteInOrder") or []} or \
                target in {_k(x) for x in tear.get("heldForOwner") or []}:
            raise Refused("The delete target is not authorized by this teardown receipt, or is held (R7-01)")
        # R8-01 (Scott: yes): fresh ownership evidence for this exact target, read after the journal head and
        # before the send, classified owned by the same rules teardown-ready uses.
        fresh = capture.get("targetRead")
        if not isinstance(fresh, dict) or not entries or \
                not entries[-1]["at"] < _utc(fresh.get("observedAtUtc"), "targetRead observedAtUtc") <= at or \
                _target_state(plan, intent["kind"], target, fresh.get("readback"), tear, fresh.get("listingPages"),
                              fresh) != "owned":
            raise Refused("A delete needs a fresh read showing this exact target is still this run's (R8-01)")
    elif intent["kind"] == "old-reopen":
        # R8-02: only the snapshot's exact old API and old jobs can be reopened.
        if target not in {_k(plan["protected"]["oldApi"])} | {_k(j) for j in plan["rollback"]["oldJobs"]}:
            raise Refused("A reopen may target only the old API or an old job (R8-02)")
        gate = _receipt(plan, capture.get("authorization"), "old-intake-gate",
                        "A reopen needs its gate receipt as capture key authorization (R7-02)")
        since, _ = _journal_since(plan, {"journal": journal}, gate)
        gate_at = _utc(gate.get("gateAtUtc"), "gateAtUtc")
        if not since or since[0]["kind"] != "old-intake-gate" or \
                since[0]["detail"].get("gateReceiptSha256") != canonical_sha(gate) or since[0]["at"] < gate_at or \
                any(e["kind"] not in ("old-reopen", "reconcile", "old-route-verified") for e in since[1:]) or \
                at <= gate_at:
            raise Refused("The reopen is not authorized by the current gate: its record must follow the gate's head"
                          " and observation, with only reopen work since (R7-02)")
        if any(e["kind"] == "old-reopen" and e["phase"] == "intent" and
               _attempt_failed(since, e["detail"]["attemptId"]) is not False for e in since) or \
                any(e["kind"] == "old-reopen" and e["phase"] == "done" and e.get("outcome") != "ok" for e in since):
            raise Refused("A reopen under this gate failed or is unresolved: re-fence and take a new gate (R8-02, D87 Q2)")
    if intent["kind"] == "studio-restore":
        # Round 10 (R9-02): the Studio restore needs the current old-path-proven receipt; since its head only
        # Studio restore attempts and their reconciles; none unresolved; the payload is the snapshot's origin.
        proven = _receipt(plan, capture.get("authorization"), "restore (old-path-proven)",
                          "A Studio restore needs the old-path-proven receipt as capture key authorization (R9-02)")
        since, _ = _journal_since(plan, {"journal": journal}, proven)
        if any(e["kind"] not in ("studio-restore", "reconcile") for e in since) or _unresolved(entries) or \
                intent["detail"].get("to") != plan["rollback"]["studioOrigin"]:
            raise Refused("The Studio restore is not authorized by the current old-path proof, or its payload is not"
                          " the snapshot's origin (R9-02)")
        snap = _snapshot_from_capture(plan, capture)
        proven_at = _utc(proven.get("observedAtUtc"), "old-path observedAtUtc")
        if at <= proven_at or \
                intent["detail"].get("request") != _rollback_request(plan, snap, "studio-restore",
                                                                     intent["detail"].get("target")):
            raise Refused("The Studio restore must follow the old-path proof (strictly later) and carry the exact"
                          " snapshot-derived request (round 11)")
        # A running Container App alone does not prove the old route still exists.
        fresh = _cap(capture, "freshOldRoute")
        read_at = _utc(_cap(fresh, "observedAtUtc"), "freshOldRoute observedAtUtc")
        if not proven_at < read_at <= at or (at - read_at).total_seconds() > 60:
            raise Refused("The old-route read must be fresh and follow the old-path proof")
        now = _project(plan, _cap(fresh, "readback"))
        _, jobs = _snapshot(plan, _cap(capture, "snapshot").encode("utf-8"))
        _old_path_equal(snap, jobs, now)
        _old_route_running(now)
        _fresh_old_route_proof(snap, fresh, proven_at, read_at)
    if intent["kind"] == "old-reopen":
        # Round 10 (R9-02): the reopen carries the digest of the exact snapshot-derived payload it will apply.
        snap = _snapshot_from_capture(plan, capture)
        if intent["detail"].get("request") != _rollback_request(plan, snap, "old-reopen", intent["detail"]["target"]):
            raise Refused("The reopen request is not the exact snapshot-derived request (R9-02, round 11)")
    if intent["kind"] in DESTRUCTIVE | {"old-reopen", "studio-restore"} and \
            intent["detail"].get("authorizationSha256") != canonical_sha(capture.get("authorization")):
        raise Refused("The intent must carry the digest of the receipt that authorizes it (R8 answer)")
    return {"result": "PASS", "check": "pre-dispatch", "entry": entry}


def _bind_receipts(values, spec, plan_sha):
    """M4: every consumed receipt, positional or nested, must name these exact plan bytes."""
    for i, (kind, value) in enumerate(zip(spec[1:], values[1:]), start=2):
        if kind == "r" and (not isinstance(value, dict) or value.get("planSha256") != plan_sha):
            raise Refused(f"Receipt argument {i} is missing planSha256 or names different plan bytes")
        if kind in "rj":
            for where, receipt in _nested_receipts(value, f"argument {i}"):
                if receipt.get("planSha256") != plan_sha:
                    raise Refused(f"Nested receipt in {where} is missing planSha256 or names different plan bytes")


SPECS = {"preflight": "jbj", "gate-old-intake": "jrj", "check-whatif-network": "jjbb", "verify-network": "jrbbj",
         "check-whatif-roles": "jrjbb", "verify-roles": "jrrbbj", "verify-full": "jrj", "verify-smoke": "jrj",
         "verify-public-off": "jrbj", "verify-probe": "jrrrjj", "verify-quiesce": "jj", "verify-restore": "jbj",
         "teardown-ready": "jrrj", "verify-gone": "jrrj", "complete": "jrrr", "pre-dispatch": "jj",
         "rollback-request": "jbj"}
FUNCS = {"preflight": preflight, "gate-old-intake": gate_old_intake, "check-whatif-network": check_whatif_network, "verify-network": verify_network,
         "check-whatif-roles": check_whatif_roles, "verify-roles": verify_roles, "verify-full": verify_full,
         "verify-smoke": verify_smoke, "verify-public-off": verify_public_off, "verify-probe": verify_probe,
         "verify-quiesce": verify_quiesce, "verify-restore": verify_restore, "teardown-ready": teardown_ready,
         "verify-gone": verify_gone, "complete": complete, "pre-dispatch": pre_dispatch,
         "rollback-request": rollback_request}


def run(argv):
    cmd, args = argv[1] if len(argv) > 1 else "", argv[2:]
    if cmd == "plan" and len(args) == 3:
        inputs = Input(args[2])
        now = datetime.datetime.now(datetime.timezone.utc)
        return build_plan(args[0], args[1], inputs.json(), now=now), None
    spec = SPECS.get(cmd)
    if spec is None or len(args) != len(spec):
        return None, None
    files, values = [], []
    for kind, arg in zip(spec, args):
        item = Input(arg)
        files.append(item)
        values.append(item.raw if kind == "b" else item.json())
    _bind_receipts(values, spec, files[0].sha)
    result = FUNCS[cmd](*values)
    result.update(runId=values[0]["runId"], planSha256=files[0].sha, inputSha256=[f.sha for f in files[1:]])
    return result, files


def main(argv):
    try:
        result, _ = run(argv)
        if result is None:
            print(__doc__, file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2 if argv[1] == "plan" else None, sort_keys=True))
        return 0
    except Refused as exc:
        print(json.dumps({"result": "REFUSED", "reason": str(exc)}))
        return 1
    except (KeyError, TypeError, ValueError, AttributeError, OSError, StopIteration) as exc:
        print(json.dumps({"result": "REFUSED", "reason": f"Malformed input: {type(exc).__name__}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
