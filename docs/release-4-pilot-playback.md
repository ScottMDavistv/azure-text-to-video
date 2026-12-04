# Release 4: owner playback of the recovered R3 pilot clip

Status: offline code and tests only. Answers the ChatGPT cross-branch finding "Recovered bytes do not establish owner playback" (verdict 2026-12-01).

## Decision (Scott, 2026-12-02, ChatGPT re-review Q2: owner verification)
- **The Studio API is not widened.** It keeps Storage Blob Data Reader on the `videos` container only. A18's `infra/roles-private.bicep` (arriving with the A18 line, not this PR) pins that container with `@allowed`, so the template cannot be pointed at `oneclip-pilot`.
- **Playback is an owner verification procedure, not an access boundary.**
  - For the A12 window, Scott gets a direct read role on `oneclip-pilot`. Granting it is its own approval.
  - The owner script (`backend/one_clip_owner_playback.py`, called by the B7 script) proves that what he plays is the exact A10 clip, settled against its own verified receipt.
  - The script doesn't stop Scott reading the container another way. It exists to prove what he reads.

## Order (each step refuses unless the previous one is durable)
1. **Collect** (`one_clip_collect`, A20.2) writes the exact A10 bytes to `oneclip-pilot/renders/<job>.mp4`. The job stays `processing` with `billingStatus=awaiting_verified_charge`.
2. **Settle** (`settle_one_clip`) runs with `ENABLE_ONE_CLIP_SETTLEMENT` only. Every render and paid switch is off and no render key is present. The two read keys are passed in memory. The reservation becomes `settled`, carrying the verified receipt key and the original provider request ID.
3. **Finalize** (`finalize_paid_job`) sets the job to `completed` with `billingStatus=settled`.
4. **Owner read** (`read_pilot_for_owner`), allowed only after step 3:
   - the job, project and owner must be the A10 pilot's, and the container must be `oneclip-pilot` (re-review R4-09);
   - the caller must be the job's owner (`authorize_job`, owner-only);
   - the container must be private;
   - the blob name must be exactly `renders/<job>.mp4`;
   - the bytes' sha256 and byte count must equal both the job row and the pinned A10 values;
   - the reservation must be settled with a receipt key, for the original provider request `01a2348b…`.

   Anything else is refused, and nothing is written.

## What is enforced today
- `read_pilot_for_owner` is offline code with tests. The B7 owner script that calls it is still to be written.
- The read role on `oneclip-pilot` is requested only together with that reviewed script.

## Who can read the container
- **Live, once the B7 script is reviewed:** Scott's user gets Storage Blob Data Reader on `oneclip-pilot` only, for the A12 window. It is a direct role. The script verifies what he reads but does not restrict it. It is a role change with its own approval, and the A18 runbook's §4 effective-role inventory (`docs/release-4-private-network.md`, arriving with the A18 line) verifies it.
- **No one else:** no other identity gets a new role on that container.
- **Denial check:** the non-owner check is a live read-only test. A different signed-in user gets 403 from Storage.

## Tests (offline)
`backend/tests/test_r4_integrated_paid_off.py`:
- collect → verify → settle with render switches off, no render key and zero new submits;
- settlement refuses if a render key or render switch appears;
- an owner read before settlement is refused;
- an owner read after finalization returns the exact bytes;
- non-owner, wrong owner, public container, tampered bytes and an unsettled reservation are each refused;
- the API role template never mentions `oneclip-pilot`.
