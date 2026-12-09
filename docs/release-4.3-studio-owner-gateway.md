# Release 4.3: temporary owner-only Studio entry (read-only gateway)

Offline build only. Nothing here is pushed, published, deployed or applied.

## What it is

One new Container App, `ca-textvideo-studio-owner-v43`, in the existing environment
`cae-textvideo-priv` (rg `rg-textvideo-r4-window`, East US). It serves the existing
Studio frontend and forwards a fixed list of project **reads** to one upstream:

`https://ca-textvideo-api-priv.internal.livelystone-efc4330f.eastus.azurecontainerapps.io`

It has no write path and no switch that adds one. The working 4.1 Studio (WSL,
`http://localhost:5173`) is not touched by anything in this build.

## Request handling (in order)

| Step | Check | Result if it fails |
|---|---|---|
| 1 | Path hygiene: ASCII, no `%`-encoding, no `//`, `.` or `..` segments, short query | 400 |
| 2 | `/healthz`, or a file from the built Studio shell (exact paths loaded at start) | served without a session |
| 3a | `/projects/...` with any method other than GET | **405 before identity is read** |
| 3b | Owner binding configured (`STUDIO_OWNER_ENTRA_OBJECT_ID`, `STUDIO_OWNER_PROJECT_ID`, exact lowercase UUIDs, not nil; `STUDIO_ENTRY_EXPIRES_UTC`) and the window end not reached | 503, fail closed |
| 3c | Bearer token: RS256 signature from the pinned tenant's JWKS; issuer `https://login.microsoftonline.com/773e9051-…/v2.0`; audience `a5a09b74-…` (API app); `tid`; `ver` 2.0; `exp`/`nbf`/`iat` (30 s leeway); `scp` contains `access_as_user`; `azp` is the Studio SPA `6d5e9e96-…`; `oid` present | 401 (invalid/expired), 403 (scope/client), 503 (keys unavailable) |
| 3d | Token `oid` equals the bound owner object ID | 403 |
| 3e | Route is on the allowlist (below), query only `after=<uuid>` on the job list | 404 / 400 |
| 3f | A project ID in the path equals the bound project | 403 |
| 3g | Forward to the fixed upstream; the API re-checks the app-user mapping and project membership | see below |

Allowlisted reads (GET only): `/projects/studio-projects`, `/projects/{p}/jobs`,
`/projects/{p}/jobs/{j}`, `/projects/{p}/jobs/{j}/video/metadata`, `/projects/{p}/jobs/{j}/video`,
`/projects/{p}/vocabulary`. The project list is filtered to the bound project before it is
returned. Everything else, including every `studio-admin` route,
`/holds`, `/admin/*` and every job write, is refused before a connection is opened.

**Upstream answers.** Upstream request headers are rebuilt from scratch: `Host`, the caller's
`Authorization`, a fixed `Accept`, a fixed `User-Agent`, `Connection: close`. No cookie or
forwarded header passes. A 200 is passed only if it is JSON (≤ 1 MiB, parses, length matches)
or, on the video route, `video/mp4` with a declared length ≤ 100 MiB that the stream matches
exactly. 401/403/404/409/413/503 are returned with the gateway's own fixed body (the API's body
is never echoed). Any 3xx, `Location`, `Content-Encoding`, `Transfer-Encoding`, repeated framing
header, other status or malformed body is **held** (502). A connection failure is held (503).
Redirects are never followed.

**Logs.** One JSON line per request: method, route name, status, decision code, milliseconds.
Never a token, cookie, path ID, query, prompt or body. uvicorn's access log is off.

## Owner binding (required at deployment)

The shared SPA registration is not an owner gate; the gateway is. It binds to:

- `STUDIO_OWNER_ENTRA_OBJECT_ID`: the owner's Entra **object ID** in tenant `773e9051-…`.
  The legacy 4.1 owner UUID is an application user ID and must not be used here.
  It must be read back from Entra for the signed-in owner at deployment (for example
  `az ad signed-in-user show --query id -o tsv` from Scott's own sign-in).
- `STUDIO_OWNER_PROJECT_ID`: the one existing project to read.

The gateway cannot read the `project-oidc-users` mapping or membership rows (it has no storage
identity, by design). The private API enforces both again on every forwarded read, and its
denial is passed back. No membership record is added or copied by this build.

## Frontend change

- `frontend/src/entraAuthCore.ts`: the exact origin
  `https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io`
  is accepted as its own redirect URI (exact match only; near misses are tested and refused).
  It works only once Entra lists it as a SPA redirect.
- `frontend/src/secureJourney.mjs`: a 405 reads "This Studio entry is read-only. Nothing was
  sent to the video service." and counts as a definite refusal, not an unknown creation outcome.

Build-time values (public, no secrets): `VITE_ENTRA_SPA_CLIENT_ID=6d5e9e96-…`,
`VITE_ENABLE_AUTHENTICATED_JOURNEY=true`, `VITE_ENABLE_STUDIO_PROJECT_PICKER=true`,
`VITE_VIDEO_API_ORIGIN=` (same-origin), `VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP=false`.
See `gateway/build_context.sh`.

## Deployment template (not applied)

`infra/v43-studio-owner-gateway.bicep` declares one Container App and two `existing`
references (the environment and a pull identity). No role assignment, secret, storage,
registry, network or API change. External ingress, HTTPS only, a single `/32` allow rule for the
owner's IP, no CORS, scale 0–1, `/healthz` probes. Tags `gatewayRun` (12-hex run ID), `windowEndUtc` and
`purpose` identify this run's app; `STUDIO_ENTRY_EXPIRES_UTC` is set from `windowEndUtc`. Parameters must pass: rg name, image
`<registry>/v43/studio-owner-gateway@sha256:<64 hex>`, canonical lowercase owner/project UUIDs,
an IPv4 owner IP. Otherwise `appInPlan` is false and nothing is declared. A malformed IP
most likely fails the deployment itself (ARM evaluates `parseCidr` eagerly), which is also fail-closed.
It was not compiled here (no Bicep CLI offline). An independent baseline reported a Windows Bicep CLI compile of this template; that receipt is not part of this commit, so compiling it again (below) remains a pre-live step.

The registry pull uses an **existing** user-assigned identity that already has AcrPull, attached
with `identitySettings.lifecycle: 'None'` so the container can never obtain its tokens. Which
identity that is must be decided at deployment; no new role grant is made here.

## Entra redirect (plan and check only; never applied by these tools)

`scripts/v43_studio_redirect_preview.py` works only on read-backs of the Studio SPA:

```
az ad app show --id 6d5e9e96-8be6-445c-9176-3b67d020612c \
  --query "{appId:appId,signInAudience:signInAudience,spa:spa.redirectUris}" -o json
```

**Add and remove follow the same steps.** Each one starts from a fresh read and changes exactly
one entry. The PATCH body keeps every unrelated entry in its order from the fresh read: localhost,
any Codespace redirect, and anything else. An old full list is never replayed. Entra may return the
same URLs in a different order: in the December 8, 2026 temporary-gateway run, two post-add reads
returned the new URL first, even though the plan appended it last.

| Step | Add | Remove |
|---|---|---|
| 1. Plan from a fresh read | `plan-add <read> <sole-writer>` | `plan-remove <add-plan> <its sha256> <read> <sole-writer>` |
| 2. Bind | record the plan file's SHA-256 | record the plan file's SHA-256 |
| 3. Recheck just before the PATCH | `check-unchanged <add-plan> <sha> <read>` | `check-unchanged <remove-plan> <sha> <read>` |
| 4. PATCH | `patchBody` from the bound plan, by the sole writer | same |
| 5. Verify from a fresh read | `verify-added <add-plan> <sha> <read>` | `verify-removed <add-plan> <sha> <remove-plan> <sha> <read>` |

- **Before the add PATCH** (between steps 2 and 3), run the lifecycle script's **`check-origin`** with
  the bound add plan: the entry it would write must equal the approved origin, the deployment's
  `studioOrigin` and the app's ingress host. If not, HOLD. Run it again with a fresh `show` before the
  signed-in read. (See "Approval-bound, create-only deployment and ownership".)
- **`plan-add`** refuses unless the app is the Studio SPA, it is single-tenant, `http://localhost:5173`
  is present, and no redirect to the entry's host exists in any spelling. It appends exactly the entry.
- **`plan-remove`** works from the **current** list: it removes only the exact entry, and reports
  entries added during the window as `addedDuringWindow`. It **stops** on ambiguous drift: the entry is
  absent or repeated; **any other redirect points to the entry's host** (a different case, scheme,
  port, path, query or trailing dot); a pre-window entry is missing; there are duplicates; localhost
  would be lost; or the app or tenant mode is wrong.
- **`check-unchanged`** requires the list to equal the plan's input exactly. It also recomputes the
  plan's one-entry change instead of trusting it, so a hand-edited plan is refused. If anything moved,
  do not PATCH: plan again from a new read.
- **`verify-added` / `verify-removed`** require exactly the planned URL membership, with each
  URL exactly once and no change in its spelling. Extra, missing, substituted or duplicate URLs
  stop the procedure. `verify-removed` also checks that every pre-window entry is still present.
  The receipt reports `orderMatchesPlan`, the original ordered `resultSha256` and the observed
  `observedOrderSha256`. Order-only differences do not require another PATCH. This tolerance
  is post-PATCH only: the final pre-PATCH snapshot still compares the ordered list exactly.
- Each plan is bound by its file SHA-256. Each PATCH is separately approved, and that approval names
  the plan's digest (the add plan's digest is also carried into `plan-remove` and `verify-removed`).
  Later steps refuse a plan that doesn't match its digest. The deployment approval record has no
  redirect field; the redirect approvals are separate documents.

The only change to the list is the line
`+https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io` (added,
later removed). No client secret, consent, app-wide assignment change, token or role grant is involved.

**What these checks cannot prove.** The PATCH replaces the whole list (last writer wins). These tools
do not rely on an `If-Match`/ETag guarantee, because Graph does not document one for this update. So
an edit made by someone else **between our last read and our PATCH can be overwritten, and the
post-PATCH read can still match**. That read proves only that the final list contains exactly the URLs
we sent.
It does not prove that nobody else wrote in between. The verify outputs say so
(`"exclusivityProven": false`).

**So, for each short window (add, then later remove):**

- Name **one sole writer** for this registration; the plans record that name.
- Coordinate with every other person or automation that edits this registration (Codespace setup,
  scripts, other admins), so that none of them writes during the window.
- **If exclusivity can't be established, hold the PATCH.** Don't change anyone's permissions or
  disable other automation to get it; that is outside this work.
- Keep the window short: `check-unchanged`, PATCH, and the fresh read-back, back to back.

**Optional secondary audit receipt** (only if separately authorized, and only if the logs are
available; not part of the gate): in the Entra audit log, under category `ApplicationManagement`,
find the successful **Update application** event whose modified property is **`AppAddress`**. Match
the exact application, the initiator (the named sole writer), the event time against the PATCH, and
the old and new values against the plan where the log shows them. A surprising actor, an extra event
in the window, or a mismatch means **investigate**; it never triggers an automatic repair. This is
retrospective evidence only: it is not a lock, not proof of exclusivity, and the absence of an event
is not clearance. Nothing in this build queries Entra. References:
<https://learn.microsoft.com/en-us/graph/api/application-update?view=graph-rest-1.0#request-headers>,
<https://learn.microsoft.com/en-us/entra/architecture/security-operations-applications#dangling-uri-and-redirect-uri-changes>.

## Approval-bound, create-only deployment and ownership

`scripts/v43_studio_gateway_lifecycle.py` takes read-backs in and writes JSON out. It makes no Azure calls.

### The approval record

Every gate checks against an **approval record**, prepared **independently of Azure's what-if
output**. Its values come from separate sources: the owner's own Entra sign-in for the object ID,
reads of the existing environment and identity, the digest from a separately approved image build,
and the owner's own public IP. Schema `v43-studio-owner-gateway-approval/2`:

| Field | Value |
|---|---|
| `tenantId`, `subscriptionId` | the approved tenant and subscription (canonical UUIDs) |
| `location`, `resourceGroup` | `eastus`, `rg-textvideo-r4-window` |
| `appResourceId` | `/subscriptions/<sub>/resourceGroups/rg-textvideo-r4-window/providers/Microsoft.App/containerApps/ca-textvideo-studio-owner-v43` |
| `managedEnvironmentId` | full ID of the **existing** `cae-textvideo-priv` in that subscription and rg |
| `pullIdentityId` | full ID of the **existing** user-assigned identity that holds AcrPull, in that rg |
| `registryServer`, `repository`, `imageDigest` | `<acr host>`, `v43/studio-owner-gateway`, `sha256:<64 hex>` |
| `ownerEntraObjectId`, `ownerProjectId` | the owner's Entra object ID and the one project |
| `ownerIngressIp` | one IPv4 address (the `/32` is implied) |
| `runId`, `windowEndUtc`, `deploymentName` | 12 hex; `YYYY-MM-DDTHH:MM:SSZ`; the exact deployment name |
| `templateSha256` | SHA-256 of the exact template file passed with `-f` to both what-if and apply |
| `environmentDefaultDomain` | the existing environment's default domain, read from the environment itself (not from the what-if). The **approved origin** is `https://ca-textvideo-studio-owner-v43.<domain>`, and it must equal the origin pinned in the frontend build, gateway and redirect planner, or the run holds. |
| `approvedBy`, `sources` | who approved it, and where each value came from |

The approver records the record's **file SHA-256** in the deployment approval. Every mode requires
that digest, and every record the script prints is anchored the same way. **No value here is
invented by this build:** the tests use synthetic values only.

**Template and parameters are bound.** Compile once (`az bicep build -f infra/v43-studio-owner-gateway.bicep
--outfile v43-gateway.json`) and approve that file's SHA-256. Use the same file for what-if and apply.
`check-approval` prints the exact parameters file the approval implies, and preflight refuses a
parameters file that says anything else. **The apply, the one write**, is exactly:

```
az deployment group create --subscription <sub> -g rg-textvideo-r4-window -n <deploymentName> \
  --mode Incremental -f v43-gateway.json -p @<params.json>
```

It uses the same compiled JSON and parameters file as the what-if, never the `.bicep` directly, and
never `--mode Complete` (which would remove every resource in the rg that the template doesn't
declare, including the API, environment and identity).

### Gates

Every ARM read, apply and delete names the approved subscription and target explicitly
(`--subscription <sub> -g rg-textvideo-r4-window`, plus `-n` with the exact app or deployment name).
Nothing relies on the CLI's default subscription.

- **`check-approval <approval> <sha>`**: validates the record and prints the parameters file.
- **`preflight`**, immediately before the approved apply. It proceeds only if all of these hold:
  - the template file's hash is the approved one, and the parameters file matches the approval exactly;
  - `az account show`, captured separately, shows the approved tenant and subscription;
  - the **target is absent**: a non-empty rg listing, entirely from the approved subscription and rg,
    contains neither its ID nor its name, **and** `az containerapp show` of the exact target failed
    with `ResourceNotFound`;
  - the what-if holds **exactly one Create, for exactly the approved resource ID**. The subscription
    the preview reports is never accepted on its own say-so. Nothing else may appear besides NoChange
    or Ignore;
  - that Create's **full payload matches the approval**, with every field below;
  - the window end is 15 minutes to 8 hours from the machine clock, with no override.

  It prints the **ownership record**.
- **Payload fields checked** (the what-if payload, and later the app read-back): resource ID, name,
  type and East US location; the tags `release`, `purpose`, `gatewayRun` and `windowEndUtc`; exactly
  the approved pull identity, and nothing else; the approved environment; no secrets; `identitySettings`
  for exactly that identity with **`lifecycle: None`**; the registry server and pull identity;
  ingress external and HTTPS-only on 8080 with no CORS and **one Allow rule for the owner's `/32`**;
  **`activeRevisionsMode` exactly `Single`**; one container with the **approved image** and **no
  startup override** (`command` and `args` each absent, `null` or `[]`; any other value or type stops);
  no init containers, volumes or extra ingress ports; container settings that are **exactly** owner,
  project and expiry, with the approved values; scale 0–1. On the **read-back**, the ingress host
  (`ingress.fqdn`, computed by Azure) is required and must be the approved origin's host; in the
  preview it is absent, and if present it must match. Anything missing or different stops the run.
- **`verify-created`**, right after the apply and **before any signed-in proof**. It checks that the
  template and parameters files are still the preflight ones and that the account context is unchanged.
  The deployment must be the approved name and ID in the approved subscription and rg, must have
  succeeded in **Incremental** mode with **exactly the approved parameters**, and its outputs must be
  `appInPlan: true` with the approved `appResourceId` and **`studioOrigin` exactly the approved origin**. Its `outputResources` must be exactly the app,
  and the only allowed other resource operation is one successful `Read` (`OK`) of the exact
  approved existing managed environment; a write or a read of a different target stops. The
  known targetless deployment-output evaluation step is separate. (Re-hashing the local files proves
  only that they didn't change; ARM's read-back can't show which file was sent, so these checks are
  what tie the apply to the approved target.) Operations must show **exactly one successful Create
  of the app with `statusCode` Created (201)** for the normal receipt. The app's full read-back must
  match the approval, and its `createdAt` must fall inside the deployment's own run (5-second tolerance
  for the normal 201 path). No new apply or rollback action is implied by this receipt.
- **When ARM records `OK` (200), stop for this instance.** The December 8, 2026 temporary gateway
  had a verified absent-before read, one app write reported as `OK`, the expected image and a creation
  timestamp in the deployment, plus an environment read. The owner accepted that instance only.
  ARM can also describe a PUT to an existing app as `Create`/`OK`, so a 200 is not independently
  conclusive. Do not redeploy to chase a 201 and do not infer ownership from the status or timestamp
  alone. If the operator can document continuous sole-writer coordination from the absent check
  through the read-back and the owner explicitly accepts that exact evidence, record the decision
  privately. Copy the binding fields that the strict verifier reports on HOLD into an acceptance
  JSON file, adding a nonempty `soleWriter`, the attestation `continuousExclusivity: true` (JSON
  boolean), and the traceable `ownerDecisionRef`. The decision must record the file's SHA-256.
  Run `verify-created-accepted-ok <the original 10 arguments> <acceptance.json> <its recorded sha256>`.
  The mode requires the same approval, ownership record, and exact parsed deployment, operation, and
  app read-backs; it reruns all other checks and requires `createdAt` inside the deployment interval
  without tolerance. It plainly marks its receipt `creationEvidence: owner-accepted-200`, not
  `arm-created-201`. A local hash and decision reference do not authenticate an owner or prove sole
  writer coordination; the operator must confirm the actual decision independently. This is not a
  standing exception, an instruction to write a redirect, or deletion approval. If evidence cannot be
  established, hold. All separate redirect, sign-in and deletion approvals/guards remain in force.
- **`check-origin`**, after `plan-add` and **before the redirect PATCH**, and again with a fresh
  `show` **before the signed-in read**. Four views of the origin must be identical: the approved origin
  (from the approval, equal to the pin), the deployment's `studioOrigin` (carried in the creation
  receipt), the app's ingress host in a fresh read-back, and the single entry the add plan would write.
  It also repeats the ownership test and requires `createdAt` to equal the receipt's. If any view is
  missing or differs, **HOLD**: no redirect write, no sign-in. It does not change the redirect planner,
  and it **complements `check-unchanged`, never replaces it**: it checks only the plan's entry and body,
  while the planner's own checks validate the whole plan.
  **Timing:** the approval's domain is checked against the pin before anything is written, but the
  environment's real domain is first seen in the deployment's `studioOrigin`. So a real domain that
  differs from the pin is caught at `verify-created`, after the app exists, and the run then holds before any
  redirect write or sign-in, and cleanup needs the separately approved deletion. To catch it earlier, read
  `az containerapp env show --subscription <sub> -g rg-textvideo-r4-window -n cae-textvideo-priv
  --query properties.defaultDomain -o tsv` during preflight evidence and compare it with the approval.
- **`predelete <...> <sole-writer>`**, before deleting: the account context, the full payload test
  (resource ID, run tag, image, window, ingress, revision mode, startup), and `createdAt` **equal to
  the receipt's**. Anything else is not this run's app and must not be deleted. It prints a **deletion
  check** naming the sole writer and the exact delete command; anchor its SHA-256.
- **`postdelete <...> <check> <sha> <...> <sole-writer>`**: the same sole writer and that exact
  deletion check; `show` reports `ResourceNotFound`, and a non-empty listing from the approved
  subscription and rg contains neither the app's ID nor its name.

Times are accepted with `Z`, an offset, or no zone (taken as UTC), with any fraction length.

### What these gates are not

- **A what-if is not a reservation.** It describes what ARM would do at that moment; it holds nothing.
- **The apply is an ordinary create-or-update PUT**, not an atomic create-only. ARM has no
  create-if-absent switch. An app that appears between the final absent check and our PUT would be
  **modified**, not created.
- **A creation receipt cannot undo a write.** `verify-created` detects such a modification afterwards:
  the status code would be "OK", or `createdAt` would fall before the run. The run then stops without
  deleting anything, but the write has already happened.
- So **one operator** runs the exact target from the final absent check through apply and read-back,
  and **no other writer** touches that target in that time. Deployment and deletion stay **separately
  approved**.
- **Deletion has the same gap.** `predelete` checks one instance at one moment; the delete is a
  separate call **by name**, so it removes whatever holds that name when it runs. A fresh read-back is
  not a lock, and naming an operator is not a lock. **`postdelete` cannot prove the right instance was
  removed**: it shows only that nothing by that ID or name exists afterwards (`"provesInstance": false`).
  Only the one-writer rule below closes that gap.

**Before the live step:** capture one real `az account show`, `az containerapp show`, deployment show
and operations list. That confirms the field shapes and time formats (location spelling, `transport`
case, `identitySettings`, `exposedPort`, `activeRevisionsMode`, how `command`/`args` appear
when unset (absent, `null` or `[]` are accepted; anything else stops), that `ingress.fqdn` is present
on the read-back, the deployment's `studioOrigin` output, the what-if Create's `after` (confirm
`ingress.fqdn` is absent there, or equals the approved host), the deployment's `mode`, parameter, output and
`outputResources` shapes and exact operation states/codes). The gate does not normalize unrecognized
operations or treat a new response shape as evidence of creation.

## Window end and closeout

**The window end is set once:** the approved `windowEndUtc`, at most 8 hours after the preflight.
It is also the gateway's `STUDIO_ENTRY_EXPIRES_UTC`. **From that moment, the gateway answers 503 to every
project route by itself.** That happens before any token check, whether or not anyone has acted. The
shell still loads, and writes stay 405. This stops data access. It does not remove the app or the redirect.

**Who and when:** Scott (owner) runs the closeout. Claude prepares each step and checks every read-back.
Closeout starts right after the first live proof is recorded, and no later than `windowEndUtc`.
If it can't finish by then, the gateway is already closed by its own expiry. The remaining steps are
done at the next session, before anything else in 4.3.

Each step is separately approved.

**Deletion: one writer from the fresh read-back through `postdelete`.** Before step 1, name **one
sole writer** for `ca-textvideo-studio-owner-v43` and coordinate with every other human or automated
writer of that exact app (other admins, scripts, pipelines) so none of them creates, updates or
deletes it until `postdelete` is recorded. Nothing here changes anyone's permissions or disables any
automation, and no script calls Azure or deletes anything by itself.

1. Fresh `az account show` and
   `az containerapp show --subscription <sub> -g rg-textvideo-r4-window -n ca-textvideo-studio-owner-v43`,
   then `predelete` with the approval, ownership record and creation receipt (each by its recorded
   digest) and the sole writer's name. Record the deletion check's SHA-256.
2. Separately approved, **by the sole writer, immediately after step 1**: exactly the `deleteCommand`
   from the deletion check (`az containerapp delete --subscription <sub> -g rg-textvideo-r4-window -n ca-textvideo-studio-owner-v43 --yes`).
3. `postdelete` with the deletion check (by its digest), the same sole writer's name, a fresh rg
   listing (`--subscription <sub>`) and the `show` error text (both required).

**HOLD deletion (do not run step 2) if any of these is true:**

- `predelete` stops for any reason (ID, name, type, tags, run tag, image, window, ingress, revision
  mode, startup override, account, or `createdAt` differs from the receipt);
- there is no named sole writer, or any other human or automated writer of this app has not
  confirmed it will not touch the app until `postdelete` is recorded;
- anything happened to the app after `predelete`, or more than 5 minutes would pass between the
  deletion check's `checkedAtUtc` and step 2 (then run step 1 again with a fresh read-back);
- the delete is not separately approved, or would use anything but the exact `deleteCommand`.

**After the delete:** if `postdelete` stops, or the app or its name reappears, **investigate**. Do
not delete again on that evidence, and do not guess which instance was removed.
4. Redirect removal: a named sole writer and no other editors; fresh read-back → `plan-remove` →
   record its digest → `check-unchanged` (fresh read-back) → PATCH with the plan's `patchBody` →
   `verify-removed` (fresh read-back).
5. The API still runs revision `ca-textvideo-api-priv--0000002` with image `sha256:72e6c6e0…840c`.

**Read-backs that prove it is closed:**

- the `postdelete` result, which shows the app absent by both ID and name and that `show` returned `ResourceNotFound` (not which instance was removed; the one-writer rule covers that)
- the `verify-removed` result, which shows the entry gone and every other URL unchanged; it reports returned order separately and does not show that nobody else wrote
- the API revision and digest read-back

4.1 is not part of any step: it runs on `http://localhost:5173`, and that redirect is never removed.

## Known limits

- Jobs created through the local paid Studio lane (`studioLane`) return 403 through this entry,
  because the API's `studio_access` accepts only loopback requests. Ordinary owner jobs read normally.
- Signing keys are refreshed at most every 5 minutes; once they pass their 1-hour lifetime and
  Entra cannot be reached, protected reads return 503 until a refresh succeeds.
