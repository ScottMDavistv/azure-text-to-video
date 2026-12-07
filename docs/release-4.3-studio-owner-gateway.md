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
The template has not been compiled here (no Bicep CLI offline): run `bicep build` and a what-if before approval.

The registry pull uses an **existing** user-assigned identity that already has AcrPull, attached
with `identitySettings.lifecycle: 'None'` so the container can never obtain its tokens. Which
identity that is must be decided at deployment; no new role grant is made here.

## Entra redirect (plan only; never applied by these tools)

`scripts/v43_studio_redirect_preview.py` works only on read-backs of the Studio SPA
(`az ad app show --id 6d5e9e96-… --query "{appId:appId,signInAudience:signInAudience,spa:spa.redirectUris}"`).

- **`add`**: the current list plus exactly one appended entry, the diff and the PATCH body. Its output
  file is the *add record*. **Its file SHA-256 is written into the approval record when the redirect
  is added**; the later steps require that digest, so an edited add record is refused. It refuses
  unless the app is the Studio SPA, single-tenant, `http://localhost:5173` is present and no redirect
  to the entry's host exists in any spelling.
- **`plan-remove <add-record> <its sha256> <fresh read-back>`** (closeout): built from the **current**
  list, never from the old one. Removes only the exact entry and keeps everything else in order,
  including entries added during the window (reported as `addedDuringWindow`). **Stops** on ambiguous
  drift: the entry absent or repeated; **any other redirect to the entry's host** (different case,
  scheme, port, path, query or trailing dot); any pre-window entry missing; duplicates; wrong app or
  tenant mode.
- **`check-unchanged <plan> <fresh read-back>`**: immediately before the PATCH. The list must equal the
  plan's input exactly, and the plan's result is recomputed (input minus the exact entry, localhost
  kept), so a hand-edited plan is refused.
- **`verify-removed <add-record> <its sha256> <plan> <fresh read-back>`**: after the PATCH. The list must
  equal the recomputed result exactly, and every pre-window entry must still be present.

The only added line is
`+https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io`.
No client secret, consent, app-wide assignment change, token or role grant is involved.

**Residual:** Graph has no conditional update for this list, so a change made between
`check-unchanged` and the PATCH could still be overwritten. `verify-removed` would then fail and the
operator stops and compares by hand; running the two back to back keeps that gap to seconds.

## Create-only deployment and ownership

`scripts/v43_studio_gateway_lifecycle.py` (read-backs in, JSON out, no Azure calls). Each record it
prints has its **file SHA-256 written into the approval record** when produced; later modes require
that digest. Embedded hashes only catch accidents.

- **`preflight`**, immediately before the approved apply. It proceeds only if no Container App named
  `ca-textvideo-studio-owner-v43` exists in the rg. The what-if (full payloads) must hold exactly
  **one Create**, for exactly that resource ID, and that Create must carry this run's `gatewayRun` tag
  and the parameters' image digest and window end. Nothing else may appear besides NoChange or Ignore
  (no Modify, Delete, Deploy or Unsupported). `runId` must be 12 hex, and the window end 15 minutes to
  8 hours from the machine clock, which has no override. It prints the **ownership record**.
- **`verify-created`**, right after the apply. The named deployment must have succeeded with this run's
  parameters. Its operations must show **exactly one successful Create of the app with
  `statusCode` Created (201)**. ARM labels every PUT "Create"; an update shows "OK" (200). The app's
  `createdAt` must fall **inside that deployment's own run** (start = timestamp − duration). So an app
  that existed before the deployment began fails, **including one created after preflight**: our PUT
  would have modified it, and its creation time gives it away. It prints the **creation receipt**.
- **`predelete`**, before deleting. It repeats the ownership test (exact ID, name and type; `gatewayRun`,
  `windowEndUtc` and `purpose` tags; image and window end as recorded). `createdAt` must also **equal
  the receipt's**. An app replaced since creation, or anyone else's app, fails and must not be deleted.
- **`postdelete`**. `az containerapp show` must report `ResourceNotFound` (required). A **non-empty**
  rg listing, every row of which is in this subscription and resource group, must contain neither the
  app's ID nor its name. That rules out an empty or wrong-subscription listing passing as proof.

Times are accepted with `Z`, an offset, or no zone (taken as UTC), with any fraction length.
**Before the live step:** capture one real `az containerapp show` and one real deployment and
operations read-back, to confirm the time formats and the new-resource `statusCode` match these fixtures.

**Residual:** ARM has no create-if-absent switch. An app created in the seconds between this
deployment's start and its PUT would be modified rather than created. In that case
the operation's `statusCode` is "OK" rather than "Created", so `verify-created` fails and the run
stops without deleting anything. If a real new-app operation turns out not to report "Created",
`verify-created` also stops (fail-closed). The gateway still closes itself at the window end, but
deletion then needs a by-hand ownership check. The pre-live read-back capture below settles this.

## Window end and closeout

**The window end is set once:** the `windowEndUtc` parameter, which is at most 8 hours after the preflight.
It is also the gateway's `STUDIO_ENTRY_EXPIRES_UTC`. **From that moment, the gateway answers 503 to every
project route by itself.** That happens before any token check, whether or not anyone has acted. The
shell still loads, and writes stay 405. This stops data access. It does not remove the app or the redirect.

**Who and when:** Scott (owner) runs the closeout. Claude prepares each step and checks every read-back.
Closeout starts right after the first live proof is recorded, and no later than `windowEndUtc`.
If it can't finish by then, the gateway is already closed by its own expiry. The remaining steps are
done at the next session, before anything else in 4.3.

Each step is separately approved:

1. `predelete` with the ownership record, the creation receipt (both by their recorded digests)
   and a fresh `az containerapp show`. If it stops, do not delete; report.
2. `az containerapp delete -g rg-textvideo-r4-window -n ca-textvideo-studio-owner-v43 --yes`.
3. `postdelete` with a fresh rg listing and the `show` error text (both required).
4. Redirect: fresh read-back → `plan-remove` (with the add record's digest) → `check-unchanged`
   (fresh read-back) → PATCH with `removePatchBody` → `verify-removed` (fresh read-back).
5. The API still runs revision `ca-textvideo-api-priv--0000002` with image `sha256:72e6c6e0…840c`.

**Read-backs that prove it is closed:**

- the `postdelete` result, which shows the app absent by both ID and name and that `show` returned `ResourceNotFound`
- the `verify-removed` result, which shows the redirect list equals the plan: the entry gone, every other entry unchanged and in order
- the API revision and digest read-back

4.1 is not part of any step: it runs on `http://localhost:5173`, and that redirect is never removed.

## Known limits

- Jobs created through the local paid Studio lane (`studioLane`) return 403 through this entry,
  because the API's `studio_access` accepts only loopback requests. Ordinary owner jobs read normally.
- Signing keys are refreshed at most every 5 minutes; once they pass their 1-hour lifetime and
  Entra cannot be reached, protected reads return 503 until a refresh succeeds.
