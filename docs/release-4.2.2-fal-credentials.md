# Release 4.2.2 Fal credential inventory

The credential owner is the Video Render environment owner. Keep separate credentials in each approved environment. These are proposed secret names, not provisioned resources or permission grants.

| Proposed secret name | Purpose | Only runtime reader | Expiry and retention |
|---|---|---|---|
| `fal-render` | Submit and read the result of the approved render. No settlement access. | Render worker managed identity | Set an expiry at provisioning. Keep the active version until replacement is verified. Disable the retired version after Fal revocation. |
| `fal-billing-read` | Read the billing evidence for settlement. Must not submit renders. | Settlement managed identity | Set an expiry at provisioning. Rotate independently of the render key. Disable the retired version after Fal revocation. |
| `fal-requests-read` | Read request metadata for settlement. Must not submit renders. | Settlement managed identity | Set an expiry at provisioning. Rotate independently of the billing key. Disable the retired version after Fal revocation. |

Record the environment, credential purpose, owner, exact version reference, expiration and rotation state. Record no secret values in the inventory. Actual environment, versions and expiry dates are not set until a separately approved provisioning step. Revoke at Fal as well as disabling the vault version. Recovering a vault object does not reauthorize a revoked provider key.

- The render and settlement identities must differ. Assign each only its documented secret scope, with no runtime create, rotate, delete or purge. The general API and browser do not read secrets. They may receive redacted readiness from the dedicated service, not values.
- An approved owner manages provisioning and rotation separately from runtime identities. The audit reader receives only events and version metadata. Keep the vault outside routine development teardown.
- Prove the exact environment, identities, permitted reads and cross-identity denials before live use. If a secret is unavailable, hold the affected operation. Do not fall back to a pasted or broader credential on the hosted path. A missing settlement credential must not release the reservation or start a render.
- Confirm a new version without submitting a paid render. If the verification or switch result is uncertain, hold and reconcile; do not replay a write or switch blindly.

This inventory does not approve creating or reading any live credential, changing access or networking, deploying code, or starting any paid operation.

## Dedicated worker configuration

The offline reader accepts `STUDIO_FAL_VAULT_NAME`, the two distinct managed
identity client IDs (`STUDIO_FAL_RENDER_CLIENT_ID` and
`STUDIO_FAL_SETTLEMENT_CLIENT_ID`), and only the version metadata required for
that worker. `AZURE_CLIENT_ID` must equal the identity for that worker. Render
uses `STUDIO_FAL_RENDER_SECRET_VERSION`. Settlement uses
`STUDIO_FAL_BILLING_SECRET_VERSION` and `STUDIO_FAL_REQUESTS_SECRET_VERSION`.
Never set Fal credential values as environment variables on this path.

The dedicated render path uses `ENABLE_STUDIO_VAULT_RENDER=true` with the
existing one-job approval and paid gates. Studio render activation and the exact
Vault switch must both be `true`; partial Studio/Vault settings do not select the
historical key path. The worker also rejects any stored Studio job presented as a
legacy job before claiming it or contacting Fal. The historical lane remains for
non-Studio jobs without Studio render activation or Vault settings. An unreadable
Vault secret still holds without fallback. The settlement-only worker
uses `studio_settlement_worker.py` and its own identity and permissions. All
render switches and credentials must be off in that process. Neither worker runs
by default.

With paid switches off, the dedicated role can run
`studio_vault_probe.py --record-readiness render` (or `settlement`) during an
approved live check. This writes only scope, status and dates. Admin diagnostics
show status and dates from that record, never contacting the vault. The view
does not report a stale, expired, different-identity or different-version probe
as verified.

## One automatic settlement attempt

The historical 4.1 Studio operator command `one_clip_settle_cli --studio`
is retired in 4.2.2. It and its Studio evidence options hold before asking
for keys or opening clients. Studio settlement uses the dedicated worker
and the guarded Admin reconciliation flow below. The separately pinned
non-Studio R3 settlement command is unchanged.

After a dedicated settlement worker verifies the saved artifact, it must create
and read back the claim for the exact job, Fal request and artifact before
checking billing. A concurrent worker or repeat sees the existing claim and
does not check again. If claim creation or readback is uncertain, stop without
checking. An unsuccessful settlement check leaves the reservation untouched and
requires Admin reconciliation of the actual job, receipt and ledger. It never
releases the claim for automatic retry. An automatic attempt may use the receipt
verifier's required revalidation before ledger commit; this is not a second
automatic attempt.

The approved-window worker can use `--watch-approved --not-after <UTC>` to
check the configured job every 30 seconds without needing an external scheduler.
It stops before the settlement cutoff, no later than 120 checks, and does not
start by default. For a single tick use `--scan-approved --not-after <UTC>`.
Either entry point considers only the approved job/project/owner in configuration. It
does not discover arbitrary jobs and never triggers a render. If the automatic
attempt ended with a definitive no-write and the current ledger still proves
that fact, the owner can request one manual check from the job's Admin timeline.
The API only records the request. The dedicated worker reads it, rechecks the
scope, verifies the media and writes only through the existing receipt
verifier. A queued request is not proof of settlement. If an unused request
expires after one hour, Admin shows Expired with read-only guidance; expiry
does not clear the request or allow another attempt. Unknown writes are a
read-only investigation, not a reason to retry.

## Rollout and rotation gates

1. **Plan only.** Record the exact subscription, retention resource group,
   routine teardown group, proposed vault, dedicated workload principal and
   client IDs, and approved workspace. Use the standalone vault preview.
   Refuse a pre-existing target for first provisioning and any surprise
   differences in the preview. Soft delete and purge protection must both read
   back enabled. No vault or role module is called from `main.bicep`.
2. **Network and roles.** Read back the exact vault and private DNS routing from
   both intended workloads. Separately show that the ordinary API identity and
   an outside network path cannot read. Hold if the approved private path is
   unavailable; do not make the vault public or widen its firewall. Use
   the access module only for the three exact secret scopes. Verify effective
   assignments, including inherited grants, for both workload identities and the
   API. Separate the provisioning operator from the audit reader and workloads.
3. **Enter credentials.** On the approved private path, the owner uses the
   Azure portal to add one version of each named secret. Confirm the vault,
   environment and name before entering a value, set expiry, and record only the
   version and date. Confirm the Billing and Requests read scopes in Fal;
   Azure RBAC cannot establish a Fal credential's scope. If a write result is
   uncertain, list version metadata from the approved operator path before any
   new write. Never paste keys into chat, a command line, or an evidence file.
4. **Verify without rendering.** Run the two approved readiness probes with
   render switches off. Check expiry, expected reads, worker cross-read denial,
   missing/disabled version holds, and a redacted Admin result. Do not infer
   provider authorization from key syntax. Confirm render scope from Fal
   key configuration without making a paid request.
5. **Rotate.** Add a new version, verify it with paid switches off, and switch
   the exact version reference only after a separate approval. Hold on a lost
   acknowledgement and read back the active reference and last probe; do not
   switch again by guess. Once the new version is verified, revoke the old key
   at Fal and disable its vault version in the approved order. If exposure is
   suspected, revoke at Fal first and hold the affected operation. Recovery of a
   deleted vault or version is a separate approval and must not restore trust in
   old credentials.
6. **Audit and alerts.** Route the dedicated vault's `AuditEvent` category to
   the approved private Log Analytics workspace. Give audit readers no secret
   value access. Alert on denied secret reads by either workload, unexpected
   identities reading the three names, and repeated failures. Use Key Vault
   `SecretNearExpiry` events and check the pinned version's expiry independently
   (the current version can differ from the pinned one). Log UTC, identity,
   operation and version metadata only. Verify alert delivery with fixtures
   before enabling the live routes.

The draft query in [studio-fal-vault-audit.kql](../infra/studio-fal-vault-audit.kql)
projects only those fields and catches a successful read with no parsed
principal as unexpected. Before using it, pin the exact target IDs, validate the
identity and operation fields against redacted events from the intended
workspace, and verify a denial, an unexpected successful read, and expiry
notification delivery. Do not silently drop unrecognized audit event shapes.
Use the published [Azure audit schema](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/azkvauditlogs)
and [Key Vault expiry event documentation](https://learn.microsoft.com/en-us/azure/event-grid/event-schema-key-vault)
for that verification.

No scheduled job, live probe, role assignment, audit destination or alert is
activated by this code change.
