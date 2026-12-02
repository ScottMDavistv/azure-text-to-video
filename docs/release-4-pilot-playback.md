# Release 4: owner playback of the recovered R3 pilot clip

Status: offline code and tests only. Answers the ChatGPT cross-branch finding "Recovered bytes do not establish owner playback" (verdict 2026-12-01).

## Decision
- **The Studio API is not widened.** It keeps Storage Blob Data Reader on the `videos` container only (`infra/roles-private.bicep`). It gets no role on `oneclip-pilot`.
- **The pilot clip is played through an owner-run, receipt-bound read** (`backend/one_clip_owner_playback.py`). It is the A12 owner check, not a Studio feature.

## Order (each step refuses unless the previous one is durable)
1. **Collect** (`one_clip_collect`, A20.2) writes the exact A10 bytes to `oneclip-pilot/renders/<job>.mp4`. The job stays `processing` with `billingStatus=awaiting_verified_charge`.
2. **Settle** (`settle_one_clip`) runs with `ENABLE_ONE_CLIP_SETTLEMENT` only. Every render and paid switch is off and no render key is present. The two read keys are passed in memory. The reservation becomes `settled`, carrying the verified receipt key and the original provider request ID.
3. **Finalize** (`finalize_paid_job`) sets the job to `completed` with `billingStatus=settled`.
4. **Owner read** (`read_pilot_for_owner`), allowed only after step 3:
   - the caller must be the job's owner (`authorize_job`, owner-only);
   - the container must be private;
   - the blob name must be exactly `renders/<job>.mp4`;
   - the bytes' sha256 and byte count must equal the job row;
   - the reservation must be settled with a receipt key.

   Anything else is refused, and nothing is written.

## What is enforced today (pre-review M-D)
- `read_pilot_for_owner` is **offline code with tests only**. Nothing calls it yet: there is no CLI or route, and its `owner_id` and `authorize_job` are supplied by the caller.
- **Until the B7 owner playback script exists and is reviewed, there is no enforced live playback path.** Granting Scott a read role on `oneclip-pilot` on its own would bypass every check above, so that role is **not** requested before the script exists.
- **The B7 script** must:
  - take the owner's identity from the signed-in session, mapped to the project's recorded owner;
  - call `read_pilot_for_owner`;
  - write the verified bytes only to Scott's folder.

  It is the only documented way to play the pilot clip.

## Who can read the container
- **Live, once the B7 script is reviewed:** Scott's user gets Storage Blob Data Reader on `oneclip-pilot` only, for the A12 window, and uses it only through that script. It is a role change with its own approval, and the §4 effective-role inventory in `docs/release-4-private-network.md` verifies it.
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
