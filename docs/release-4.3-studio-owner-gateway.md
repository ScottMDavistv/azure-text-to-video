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
| 3b | Owner binding configured (`STUDIO_OWNER_ENTRA_OBJECT_ID`, `STUDIO_OWNER_PROJECT_ID`, exact lowercase UUIDs, not nil) | 503, fail closed |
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
owner's IP, no CORS, scale 0–1, `/healthz` probes. Parameters must pass: rg name, image
`<registry>/v43/studio-owner-gateway@sha256:<64 hex>`, canonical lowercase owner/project UUIDs,
an IPv4 owner IP. Otherwise `appInPlan` is false and nothing is declared. A malformed IP
most likely fails the deployment itself (ARM evaluates `parseCidr` eagerly), which is also fail-closed.
The template has not been compiled here (no Bicep CLI offline): run `bicep build` and a what-if before approval.

The registry pull uses an **existing** user-assigned identity that already has AcrPull, attached
with `identitySettings.lifecycle: 'None'` so the container can never obtain its tokens. Which
identity that is must be decided at deployment; no new role grant is made here.

## Entra redirect (preview only)

`scripts/v43_studio_redirect_preview.py` reads a read-back of the Studio SPA registration and
prints the current list, the proposed list (current plus one entry, appended), the unified diff,
the Graph PATCH body and the exact rollback body. It refuses unless the app is the Studio SPA,
single-tenant, `http://localhost:5173` is present and the new origin is absent. The only added
line is:

```
+https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io
```

No client secret, consent, app-wide assignment change, token or role grant is involved.

## Closing the temporary entry (each step separately approved)

1. Delete the one app: `az containerapp delete -g rg-textvideo-r4-window -n ca-textvideo-studio-owner-v43`.
   Confirm `az containerapp show` returns not found and the API revision `ca-textvideo-api-priv--0000002`
   and image digest `72e6c6e0…840c` are unchanged.
2. Restore the SPA list with the preview's `rollbackPatchBody`, then read back and compare to the
   pre-change read-back exactly (localhost and the Codespace entry still present).
3. 4.1 is not part of either step: it runs on `http://localhost:5173`, whose redirect is preserved.

## Known limits

- Jobs created through the local paid Studio lane (`studioLane`) return 403 through this entry,
  because the API's `studio_access` accepts only loopback requests. Ordinary owner jobs read normally.
- Signing keys are refreshed at most every 5 minutes; once they pass their 1-hour lifetime and
  Entra cannot be reached, protected reads return 503 until a refresh succeeds.
