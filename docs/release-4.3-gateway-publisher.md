# Release 4.3: gateway-only image publisher (offline plan)

Offline only. Nothing here creates, uploads, grants, starts or spends anything. Each numbered step below is a separate owner approval. The gateway image is already built and reviewed; it is not rebuilt.

## What is copied

| | Value |
|---|---|
| Local archive | `gateway.oci.tar`, SHA-256 `3139fcec8a82360617c4bb9fc669953c1d93f35514e8faa0f2b2706b8833f81c` |
| Image manifest (linux/amd64, OCI, single platform) | `sha256:23b5149181baa460b817fdb24f9d417962a37ad0ee060d3793e5e05e666da1d7` |
| Not copied | the archive index, provenance, or anything outside the selected manifest's config and layers |
| Staging (dev, `rg-textvideo-dev`) | `acrtextvideo1794671698.azurecr.io/v43/studio-owner-gateway:a721aa4` |
| Destination (window, `rg-textvideo-r4-window`, East US) | `acrv437adb5497afca.azurecr.io/v43/studio-owner-gateway:a721aa4` |
| Runs in | the existing private environment `cae-textvideo-priv` |

The new tag is for the patched durable gateway. Do not change or overwrite the existing `05c6c74` tag.

The source, destination, repository and tag are pinned in three places, and all three must agree: the helper (`scripts/v43_publisher_worker.py`, `gateway` mode), the planner (`scripts/v43_gateway_publish_plan.py`, `PINNED`) and the approved plan file. A test checks that the helper and the planner agree.

## Why a new job

The A18 publisher copies an API **and** a worker digest. It is not repurposed and gets no dummy digests. The same helper image gains a separate `gateway` mode. A fresh job, `job-v43-gwpub-<runId>` (`infra/v43-gateway-publisher-job.bicep`), runs that mode with:
- a manual trigger, parallelism 1 and one replica;
- `replicaRetryLimit: 0` and a timeout of at most 900 s;
- 0.5 vCPU and 1 GiB;
- the existing environment.

## What the helper does (one execution, no retries)

1. It refuses anything but the pinned source, destination, repository and tag, the mounted source auth file, and the job's own name. It requires the platform's `CONTAINER_APP_JOB_NAME` and `CONTAINER_APP_JOB_EXECUTION_NAME`.
2. **Source.** It reads the manifest by digest and checks its bytes hash to that digest and are a single-platform manifest. The staged tag `:a721aa4` must return exactly the same bytes.
3. **Destination tag, read through the private path.** It rechecks that DNS resolves privately first.
   - Present with the same bytes: the receipt says **verified, no write**.
   - Present with other bytes: **HOLD**. It never overwrites.
   - Absent only on a clear `manifest unknown` or `name unknown`, with nothing suggesting the lookup itself failed.
   - Anything else (unauthorized, timeout, TLS, 5xx, empty or unexpected output): **HOLD** (absence not proven).
4. **One copy.** `skopeo copy --preserve-digests --retry-times 0`, from the source **by digest** to the destination tag.
5. **Read-back.** Reading by digest and by tag must both return the source bytes exactly. Otherwise **HOLD**, and the outcome is `uncertain`, never a pass.

Every skopeo call uses `--retry-times 0`. No error text or credential is printed.

## The receipt (one sanitized JSON line in the job log)

```json
{"schema":"v43-gateway-publish-receipt/1","planSha256":"<64 hex>",
 "jobName":"job-v43-gwpub-<runId>","executionName":"job-v43-gwpub-<runId>-<suffix>",
 "repository":"v43/studio-owner-gateway","tag":"a721aa4",
 "manifestDigest":"sha256:23b51491…a1d7","sourceManifestDigest":"sha256:23b51491…a1d7",
 "destinationBefore":"absent|present_matching|present_different|unknown",
 "destinationManifestDigest":"sha256:23b51491…a1d7 or null","copyAttempted":true,
 "outcome":"copied_verified|already_present_verified_no_write|uncertain|held",
 "retryAuthorized":false,"overwriteAuthorized":false,"terminal":"completed|held","reason":"<code, if held>"}
```

`verify-receipt` ties it to the job: the job's execution listing must hold **exactly one** execution, with no continuation page. Its name and ID must match the receipt, and a `copied_verified` or `already_present…` result needs execution status `Succeeded`.

## Access (all temporary, each named and scoped)

| Purpose | Identity | Scope | Actions |
|---|---|---|---|
| Dev upload of the gateway | token `v43gw-<run>-upload` (dev ACR) | `v43/studio-owner-gateway` | content read and write |
| Job reads the source | token `v43gw-<run>-read`, mounted as a secret file | `v43/studio-owner-gateway` | content read |
| Dev upload of the helper | token `v43gw-<run>-tool-upload` | `v43/gateway-publisher` | content read and write |
| Platform pulls the helper | token `v43gw-<run>-tool-pull` (job registry config) | `v43/gateway-publisher` | content read |
| Destination write and read | managed identity `id-textvideo-v43-gw-publisher` + one **Container Registry Repository Writer** assignment, ABAC-conditioned to `v43/studio-owner-gateway` (`infra/v43-gateway-publisher-access.bicep`) | that repository only | content and metadata read and write |

All four tokens are created **disabled** (`infra/v43-gateway-staging-tokens.bicep`). Enable each one only for its step, with a password that expires within hours. These templates make no public network change, enable no admin user, and grant nothing registry-wide. No token, password or auth file is put in git, arguments, logs, receipts or evidence.

**Secret delivery.** The two job secrets (`toolPullPassword`, `sourceReadAuthFile`) are secure parameters. Supply them either by letting the deployment prompt for them interactively, or from a parameters file written with mode 0600 outside the repository and deleted right after the deployment. Never put them inline on the command line, where they would land in shell history and process arguments.

**Precondition (read-only):** the destination registry must already be in `AbacRepositoryPermissions` mode, with public network access disabled, the admin user and anonymous pull off, and trusted-services bypass off. Check it with `verify-registry <plan> <sha> <registry GET>`. If it stops, **HOLD**: without that mode the repository condition would not limit the grant.

## Steps (each separately approved)

0. **Plan.** Write `plan.json` (schema `v43-gateway-publish-plan/1`), record its SHA-256, and run `check-plan`. It prints the exact resources, access, job parameters and cost bound. It holds on any changed scope.
1. **Helper image.** Build it from the new commit with `bash scripts/v43_build_publisher_local.sh <commit> <new-dir>` from the approved checkout. (The PC's Defender policy has blocked Python downloads before, so a Codespace is likely.) Record the manifest digest from `publisher.oci.json` as `helperDigest`. The gateway image is not rebuilt.
2. **Staging upload.** Deploy the four disabled tokens, then enable `upload` and `tool-upload` only.
   - `stage-layout <archive> <archive-sha> <manifest-digest> <new-dir>` writes a layout with exactly the pinned manifest and its referenced config and layers, byte for byte. The input must match the archive SHA-256 above.
   - Gateway: `skopeo copy --preserve-digests --retry-times 0 oci:<dir>:a721aa4 docker://acrtextvideo1794671698.azurecr.io/v43/studio-owner-gateway:a721aa4`
   - Helper: `skopeo copy --preserve-digests --retry-times 0 oci-archive:<publisher.oci.tar> docker://acrtextvideo1794671698.azurecr.io/v43/gateway-publisher:<commit12>`
   - Read back each with `skopeo inspect --raw … | sha256sum`; each must equal its pinned digest. Disable both upload tokens right away.
3. **Destination access.** Run `verify-registry` on a fresh `az resource show --ids /subscriptions/<sub>/resourceGroups/rg-textvideo-r4-window/providers/Microsoft.ContainerRegistry/registries/acrv437adb5497afca --api-version 2025-11-01 -o json`. (Not `az acr show`: that flattens the settings out of `properties`, and the check would stop.) Deploy the identity and the one conditioned grant, then read back that it is the only grant for that identity.
4. **Job.** Require the job name to be absent. Enable `read` and `tool-pull`, deploy the job with the two secure parameters, and run `verify-job` on the read-back. It checks the image, arguments, trigger, replicas, retries, timeout and resources, and also the access-bearing settings: the helper pull uses exactly the `tool-pull` token, the identity setting and lifecycle, the two secret names, the secret volume and mount, and the single `AZURE_CLIENT_ID` setting. Require an empty execution history.
5. **One start, sole writer.** Name the **one sole writer** for the destination tag, and confirm no other person or automation writes `v43/studio-owner-gateway` until closeout. Only after explicit start approval, send the `startRequest` from `check-plan` once through the approved operator transport. It pins the exact ARM job, `POST`, `Content-Type: application/json`, and the literal UTF-8 body `{}` (two bytes, no overrides). Don't use a bodyless command, a JSON string containing braces, or a job template as the body. The offline plan supplies no access token and cannot send the request.
   Capture the first response, execution listing and receipt line, then run `verify-receipt`. For a 415 or any unconfirmed start, inspect the complete history for that exact job and hold; do not infer permission to retry even if history is empty. A new attempt needs a new run ID, plan and approval.
6. **Closeout** (after success **or** failure): disable all four tokens. Remove the destination grant (its own deletion approval). Then read back the tokens' `status: disabled`, `RoleAssignmentNotFound` for the grant, and the destination tag (a digest, `absent` or `unknown`). Run `verify-closeout <plan> <sha> <receipt> <closeout>`.
   - After a verified receipt, the tag must still be the pinned digest.
   - After a held receipt, it closes as `closed_after_hold` and records the observed tag state. Investigate; never retry automatically.
   - If the run printed no receipt (timeout or crash), close it with the explicit marker `{"schema":"v43-gateway-publish-no-receipt/1","planSha256":"<sha>","noReceipt":true}`. **Manual check:** the job's execution listing must still show exactly the one execution (`verify-closeout` does not read it).
   - A disabled token stops new sign-ins; it does not prove that earlier sessions ended.
   - Staging images, scope maps, the identity and the job are **kept**. Deleting any of them needs a separate approval.

**HOLD (stop, write nothing more) if:**
- any check above stops;
- the plan's scope changed;
- the destination tag points elsewhere, or its absence isn't proven;
- the read-back differs;
- there is more than one execution;
- there is no named sole writer;
- the registry is not in ABAC mode.

Never overwrite, retry or delete on a guess.

## Cost (one run plus closeout)

| Item | Bound |
|---|---|
| Job compute, worst case 900 s × (0.5 vCPU + 1 GiB) at East US list rates of $0.000024/vCPU-s and $0.000003/GiB-s | **$0.0135** (usually $0, within the monthly free grant of 180,000 vCPU-s and 360,000 GiB-s) |
| Private endpoint data, about 0.25 GB at $0.01/GB | $0.0025 |
| Log ingestion, about 1 MB | under $0.003 |
| Tokens, scope maps, identity, role assignment, a manual job with no runs | $0 |
| Registry storage (+52 MB each), within the included storage | $0 |
| **Total bound** | **about $0.02**, against the $0.20 cap |

**Not priced here:** the per-second rates still need confirming on the pricing page (it did not show them in this session). Also unpriced:
- the staging registry's region (cross-region egress would add about $0.005);
- any NAT or firewall data processing on the job's outbound path to the staging registry;
- Microsoft Defender for Cloud container-registry scanning of the two pushes, if that plan is on.

## Live assumptions (unverified)

- Container Apps injects `CONTAINER_APP_JOB_NAME` and `CONTAINER_APP_JOB_EXECUTION_NAME` (documented), and the execution name is `<job>-<suffix>`.
- skopeo 1.9.3's text for a missing tag or repository contains `manifest unknown` or `name unknown`. If it differs, the run holds without writing.
- `skopeo inspect` accepts `--retry-times`.
- ACR accepts the OCI manifest unchanged with `--preserve-digests`. The read-back digest check settles this either way.
- The registry read-back includes `roleAssignmentMode` at api-version 2025-11-01; if it is missing, `verify-registry` stops. The destination registry is in ABAC repository-permissions mode (checked by `verify-registry`), and the Repository Writer role covers both read and write.
- The job read-back's shapes for registries, secrets, volumes and mounts match what `verify-job` expects. If they differ, it stops before the start.
- The private environment can reach the staging registry over its existing outbound path.
