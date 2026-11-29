# Worker build pinning (Release 3, A4) — offline, HOLD

Base: main `6b972aac616b22f311d76f710445a779ac153b45`. No image was built, pulled or pushed;
no registry, deployment or Azure action occurred. The Studio/API image is not touched.

## What is pinned in this change

| Input | Pin |
|---|---|
| Target architecture | `FROM` pins the linux/amd64 image manifest digest (not the multi-arch index); build with `--platform linux/amd64`. A constant `FROM --platform` fails `docker build --check` (FromPlatformFlagConstDisallowed) |
| Python dependencies | `backend/worker-requirements.lock`: 21 packages, exact versions, sha256 of every cp312 linux/amd64 wheel; installed with `--require-hashes --only-binary=:all: --no-deps` |
| Base image | `python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d` (linux/amd64 manifest) — committed |
| OS packages | Debian `snapshot.debian.org/20261127T000000Z` for main and security — committed |
| FFmpeg | `ffmpeg=7:5.1.9-0+deb12u1` from that snapshot — committed |
| Runtime user | `USER 10001:10001` (non-root, approved by Scott) |
| Default command | unchanged: `python worker_runtime.py --check` |

The worker lock is the import closure of `worker_runtime`, `synthetic_worker_cli`,
`budgeted_worker_service` and `fal_auth_diagnostic`: Azure Core/Identity/Tables/Blob/Queue,
`requests`, and their transitive dependencies. It drops FastAPI, uvicorn, openai, pydantic and
the unpinned `fal-client>=0.10,<1` from the worker image. Versions that also appear in the API
`requirements.txt` are identical (tested). `requirements.txt` itself is not a complete lock: it
omits transitive packages such as multidict, propcache and yarl.

`scripts/check_worker_build_inputs.py` refuses the recipe while any placeholder, tag-only base,
floating snapshot, unversioned FFmpeg, upgrade step or unhashed lock line remains. Today it
returns `WORKER_BUILD_INPUTS_PINNED` for the committed recipe.

## Local smoke test (no Docker; this workspace cannot reach container registries or Debian)

`scripts/worker_local_smoke.py <app-dir> <python>` with the app directory staged exactly like
the image payload (top-level `backend/*.py`), a Python 3.12 venv built only from the lock,
`env` scrubbed, sockets and DNS denied:

1. `worker_runtime.py --check` with no credentials: exit 0, readiness reports no credential,
   consumption, live rendering or durable cost enforcement.
2. `worker_runtime.py --run --max-iterations 1`: exit 2, "Worker startup blocked" (fail closed).
3. Synthetic 300-second MP4 render through FFmpeg, `validate_mp4` accepts it; three invalid
   inputs rejected.
4. `run_with_signals` with a stubbed Fal renderer: SIGTERM stops cleanly, handler restored.

Limits: host FFmpeg was 6.1.1 (Ubuntu), not the image's pinned Debian build; the run was as
root in this workspace, so non-root behaviour is proven only by the in-image smoke run.

## Image build, digest and provenance (separately approved step, not done)

On a machine with registry access, no credentials mounted, and no push:
1. The committed pins are verified, not rewritten: the base digest must be a single
   image manifest and the snapshot must still offer exactly the pinned FFmpeg; the checker
   must print `WORKER_BUILD_INPUTS_PINNED`.
2. `docker buildx build --platform linux/amd64 --provenance=mode=max --sbom=true
   --output type=oci,dest=worker.oci.tar -f backend/Dockerfile.worker backend`.
   Record the resulting manifest digest from the OCI index, the SBOM and provenance digests,
   and the source SHA of the commit built.
3. Load the image and rerun the four smoke scenarios inside it with `--network none`, as UID 10001.
4. Rebuild once more from the same inputs; differing manifest digests mean the build is not
   reproducible and the pilot pins the first digest only after review.

## Disposable pilot: disable, remove, rollback

- **Disable:** the pilot job is Manual with retry 0; not starting it is the disable state. The
  paid path additionally needs `ENABLE_PAID_FAL_WORKER=true` and the explicit call-site flag,
  both default-off.
- **Remove:** delete only the pilot job and its image reference per the approved teardown
  inventory; the image digest stays in the registry until separately approved cleanup.
- **Rollback target:** none for the pilot — it is a new disposable job, so rollback is removal.
  The existing `job-textvideo-worker-dev` is not changed; its last verified digest remains
  `sha256:219ebbe03d9b1356a4091912b4955c1987ba8a0131a4e084953ab3796b5f0646`
  (see `docs/worker-image-digest-rollback.md`).


## Committed pins (Release 3, PR #99)
The three values above were resolved by the A4 Codespace build, which built and
smoke-tested exactly this recipe (resolved Dockerfile sha256 `bf0a68c1…0166`,
identical to the committed file). They are now committed so that main's CI
`docker build --check` can parse the recipe. `scripts/build_worker_image_local.sh`
no longer substitutes values: it re-derives them from the registry and the snapshot
and HOLDs on any drift. Changing a pin is a reviewed commit.
