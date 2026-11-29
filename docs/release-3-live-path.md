# Release 3 live path: from deployed pilot job to one paid run (offline analysis)

Branch `claude/r3-b7-live-entra-path` on main `0c92318b`. Offline only: no push, CI, Azure,
Entra, Fal or spend. This lists what the intake (B9), budget (B7), API redeploy (B8) and
paid run (A10) need in the live environment, found by tracing the code, plus what this
branch adds. Items marked **LIVE** are facts about Azure/Entra that the read-only owner
script `0009` reports; nothing here assumes them.

## Chain the code enforces

1. `POST /projects/{id}/one-clip-jobs` (intake) runs only when the API has
   `ENABLE_AUTHENTICATED_VIDEO_JOBS`, `ENABLE_PROJECT_ROUTES`, `ENABLE_ONE_CLIP_INTAKE` and
   `ONE_CLIP_INTAKE_OWNER_ID`, plus `PROJECT_OIDC_ISSUER/JWKS_URL/AUDIENCE`.
2. The caller presents a signed Entra **v2** delegated token (`scp` contains
   `access_as_user`, issuer `https://login.microsoftonline.com/<tenant>/v2.0`). For a v2
   token, `aud` is the API's bare client ID.
3. The token's issuer+subject digest must have an active `project-oidc-users` row; the
   mapped user must own an active project and equal `ONE_CLIP_INTAKE_OWNER_ID`.
4. Intake reserves 50 cents against `global:fal` and `project:<id>` limits that carry
   `currency: USD`; those limits are created only by a verified finance admin
   (`provision_limit_verified`).
5. The worker job starts with an execution-time template override (A10).

## Gaps found and what this branch does

| # | Gap | Status |
|---|---|---|
| G1 | The deployed API (`textvideo-api:9c8fa57d`) predates the intake route. A new API image from merged main is needed. The API file set from main imports cleanly and the intake route answers 503 when off (checked offline). | Needs a build + push step (Codespace, like B3); queued decision. |
| G2 | `infra/backend-app.bicep` set none of the project-route, OIDC or intake settings, and its ingress is **internal only**, so the owner cannot reach intake. | **Added**: OIDC v2 settings; routes/intake switches default `false`; intake needs routes + intake + owner ID together; ingress external only for one canonical owner IPv4 address `ownerIngressIp` (explicitly IPv4: no `:` and four dot-separated parts, and the `/32` network round-trips to the same text), applied as a single `/32` allow rule; intake also needs a canonical lowercase owner UUID (36 characters, 8-4-4-4-12, lowercase hex only). Tests: `test_backend_app_intake_iac.py`, plus `test_backend_app_validators_bicep.py`, which evaluates both validators with the real Bicep CLI. The API's own runtime owner check stays a separate safeguard. |
| G3 | No production caller for `provision_limit_verified`, so B7 had no way to run. | **Added** `backend/budget_limit_cli.py`: check by default; `--execute-writes` creates both 100-cent USD limits once; never overwrites; holds on any differing or legacy (no-currency) limit; read-back decides ambiguous commits; token by hidden prompt or piped stdin only. Tests: `test_budget_limit_cli.py` (mutations caught). |
| G4 | `restricted_onboarding_cli` set audience `api://<GUID>`. With the v2 issuer the code requires, Entra's `aud` is the bare GUID, so every real token would be refused. Existing tests used `api://` with a v2 issuer, a pair Entra does not issue. | **Fixed**: shared `oidc_environment()` uses the GUID. |
| G5 | Owner registration: the only path that creates the owner's identity mapping, project and membership is first-owner enrollment, which needs **two administrators distinct from the owner** (proposer, approver). A solo owner cannot complete it. | **LIVE + decision**: 0009 shows whether the owner is already registered and which tenant accounts exist. |
| G6 | Tokens: the owner needs an `access_as_user` v2 token. Options: Azure CLI as an authorized client of the API app (`az account get-access-token --scope api://<GUID>/access_as_user`), or the SPA client. Requires the API app's `requestedAccessTokenVersion` = 2. | **LIVE + decision** (Entra app change is a role/config gate). |
| G7 | Starting a job execution with an override replaces the job's **entire** template; a hand-written override can drop `FAL_KEY` or the hard-off switches. | **Added** `scripts/one_clip_start_template.py`: first binds the whole approved job: exact ARM ID, location, environment `cae-textvideo-dev`, workload profile `Consumption`, identity type exactly `UserAssigned` with only the pilot identity, Manual/1800 s/0 retries/1×1, and the one secret and one registry with no extra fields set. Then it verifies the template and emits one that changes only the args and the four switches. Tests: `test_one_clip_start_template.py`. |
| G8 | The pilot job sets `workloadProfileName: 'Consumption'`, valid only in a workload-profiles environment. | **LIVE**: 0009 and the B8 what-if (0010) show it. |
| G9 | The deployed API has no legacy `/jobs` token secret, but the template required `jobsApiTokenSecretUri` (`jobs-api-access-token`, absent from Key Vault), so a redeploy would fail. | **Fixed (Scott chose: make it optional)**: an empty URI means no secret and no `API_ACCESS_TOKEN`; `/jobs` stays closed because it requires that token, and `ALLOW_UNAUTHENTICATED_DEV` stays `false`. |

## Cost bound (eastus retail, checked 2026-11-28)

- Fal Wan v2.6 720p: $0.10 per second, 5 s = **$0.50**, reserved before submit.
- Pilot job, worst case 1800 s at 0.5 vCPU / 1 GiB: 1800 x 0.5 x $0.000024 + 1800 x 1 x
  $0.000003 = **$0.027**, before the monthly free grant (180,000 vCPU-s, 360,000 GiB-s).
- API with external ingress for the intake window: a few requests, effectively $0.
- Total new spend bound ≈ **$0.53**, under the $1.00 limits (B7). ACR Basic and storage are
  pre-existing.

## Tests (offline, this branch)

Full backend suite with the Bicep CLI 0.49.2 on PATH: 1382 passed, 79 skipped, 0 failed
(the 12 earlier failures were the missing CLI). Repository `tests/`: 392 passed, 1 skipped.
All seven `infra/*.bicep` files compile.

## Residual risk

- While routes are on, the other project routes are reachable to registered identities
  only; the window is the intake step, and routes go off with intake.
- Owner-IP ingress depends on the owner's public IP being stable for the window.
- The Fal permission string for the custom Requests READ key is assumed
  `models:requests:read`; 0008 `-CheckOnly` proves or refutes it before any write.
