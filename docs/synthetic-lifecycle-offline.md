# Synthetic lifecycle: offline review candidate

This candidate stacks locally on independently reviewed Draft #95 commit
9a11d7037515142871895532742849e8aa15b077, not directly on protected main
1a4c25c93562572958d760abc0b26799c966cf52. No workflow or deployment changes.

| Approved slice | Code | Evidence |
|---|---|---|
| API-01 attempt ownership/finalization | synthetic_attempts.py, synthetic_artifacts.py, worker.py, synthetic_worker_cli.py; playback identity in video_routes.py | test_synthetic_attempts.py; real Azurite/FFmpeg journey |
| API-02 selected bounded dispatch | dispatch_recovery.py, dispatch_reconcile_cli.py | test_selected_synthetic_recovery.py, existing dispatch tests |
| API-03 inspect/explicit repair | job_admin_routes.py, strict cancellation ETags, stale/poison/legacy transition fences | test_synthetic_repair_api.py, attempt tests and existing admin tests |
| API-06 regressions | backend/tests/lifecycle_fixtures.py and tests above | committed-row lost acknowledgements, conditional races, private identity/integrity, duplicate delivery and playback denial |

## State and operator procedure

The existing explicit synthetic worker CLI claims once with a conditional Table
write. It records an immutable attempt identity and random ownership token,
then records expected artifact path, SHA-256, size and job/project/owner identity
before uploading. The private store never overwrites or deletes. Completion
requires bounded ETag-bound readback of matching bytes and metadata, followed by
a conditional Table transition. A lost acknowledgement leaves the durable state
for inspection; it does not prove failure. Existing generic transitions, stale
recovery and poison reconciliation cannot fail an owned attempt.

GET /admin/jobs/{id}/synthetic-recovery is read-only under the existing operator
authorization. Timestamp expiry alone does not permit takeover or rerender.
POST /admin/jobs/{id}/repair-synthetic-finalization additionally requires
ENABLE_SYNTHETIC_FINALIZATION_REPAIR=true, existing synthetic readiness, exact
attempt and ETag, and explicit confirmed_worker_stopped=true. This assertion is
an operator prerequisite, not independently verified process-stop evidence.
Repair rotates ownership first, verifies existing bytes, then conditionally
finalizes. Missing or contradictory evidence stays held. Repeated verified
completion is idempotent. No repair creates, requeues, renders or deletes media.
A physically in-flight old upload cannot be atomically stopped across Table and
Blob: it may leave only its immutable private attempt object. Its old ownership
cannot promote the job; a later explicit repair can verify that object.

The selected dispatch CLI defaults to legacy. Synthetic --run-once requires both
ENABLE_DISPATCH_RECONCILIATION and ENABLE_SYNTHETIC_DISPATCH_RECONCILIATION plus
existing readiness; --check is local only. It preserves limits, cursor, ETag
leases and unknown-send holds. After an expired dispatch lease an explicitly
invoked reconciliation can redeliver; durable execution claim prevents rerender.
No scheduler or automatic replay was added. No paid lane is accepted.

## Limits and future gates

All switches remain default-off; no production configuration was changed.
Existing operator authentication is preserved, not an Entra role/MFA decision.
Real deployment, identities, scope, private storage settings, process-stop
confirmation and any operational activation require separate owner decisions
and live evidence. Emulator tests prove local SDK behavior, not Azure availability,
identity or deployment. Unit MP4 fixtures are signature-only lifecycle inputs;
the existing real synthetic renderer is exercised separately with FFmpeg/ffprobe.
No provider execution, payment, history, quota, member cancellation or automatic
schedule is included. Monitoring integration is only fixed event categories
synthetic_completed and synthetic_not_claimed; monitoring code is untouched.
