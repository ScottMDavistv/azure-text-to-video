# R184 operational diagnostics (offline candidate)

This change is additive: **telemetry is not a ledger receipt, permission, owner
confirmation, or proof that a provider request was sent**. The v3 JSON response
and refusal codes, owner token age/single-use, reconciliation rules, Stop/fence,
provider send deadline and existing 15-minute challenge / 10-minute evidence /
2-minute latest-reading gates are unchanged. No production rollout is implied.

## What to search

Search ConsoleLogs for `r184.*`, parse the JSON after the log envelope, and group
by `correlation_id`. Studio generates one UUID per same-origin ledger request;
the gateway validates it or creates one, forwards it to the API, and the ledger
client propagates it to the writer. Correlation is **not** an auth header. The
browser's console logs request IDs and status only, no auth values or response
body. If the browser timed out before receiving a response, its locally generated
ID still correlates with any upstream events. A missing log is not proof that a
request never happened.

| Event | Interpretation |
|---|---|
| `r184.activation_check` | Challenge remaining time and fixed predicate; the policy-check code identifies why policy/scope is invalid without the policy contents. |
| `r184.activation_evidence` | Specific failed or successful reconciliation predicate, generation, observation age, window age, limit and remaining milliseconds; request/bill counts and unmatched counts where evaluated; open conflict/anomaly counts when checked. Scope/epoch and current claim appear on the full evidence decision. `retryable=true` identifies a transient evidence gate, not permission to auto-repeat an owner command. |
| `r184.collector_tick` | Observation and reconciliation row facts plus a separately labeled final tick commit. Generation, epoch, claim, configured environment/account and observed timestamp join the independently scheduled collector to the writer; read status is not inferred from row count. Observed request/bill ID counts are not unmatched counts; the writer computes unmatched counts during its existing reconciliation check without extra storage reads. |
| `r184.api_request`, `r184.ledger_exchange`, `r184.writer_command` | Route/command (not raw URL), duration, status, fixed outcome/reason. A receipt mismatch or transport failure is unknown/retry according to the existing client rules. After a lost reply, use the existing receipt read-back; do not automatically resend. |
| `r184.gateway_request` | Gateway result, same UUID, upstream code, connection (DNS/TCP/TLS), request write, response-header wait and total duration; category distinguishes transport/body timeout or failure. Connection time is present only if a connection was actually measured. |
| `r184.worker_shot`, `r184.writer_command`, `r184.settlement_tick` | Item/attempt/approval correlation where canonical, actual submission classification, recorded vs bound, authorization issued vs state-only, approved maximum and initial hold, settlement *entry counts* (not inferred accounting totals). |
| `r184.startup` | Revision/replica (if provided by Azure), start/ready timestamps and application initialization elapsed time. This is not proof that ingress is accepting traffic. |

Events are size-limited and best-effort through a nonblocking stderr pipe. On
unsupported sinks or backpressure events may be dropped; no critical operation
is blocked by telemetry. Retain ordinary service/ledger receipts. Browser logs
are local diagnostic output, not uploaded to a new external logging service.

Example with synthetic values, showing the shape of the failure Scott saw:

```json
{"event":"r184.activation_evidence","predicate":"observation_age","generation":790,"age_ms":628000,"limit_ms":600000,"remaining_ms":-28000,"outcome":"refused","retryable":false}
```

The production console timeline can bound age, but only the new writer event
identifies the exact stored timestamp and predicate. The ledger remains the
system of record; the event is advisory. IDs of unbound bills/requests, raw
payloads/prompts, credentials, owner tokens, nonces, signed URLs and raw error
text are not included in new events. Existing logs are not assigned new data
access rights.

## Studio

Status refresh is read-only and at most three attempts on timeout/unavailable.
The current status result and last-success timestamp are separate from any
previous error. A success clears only the stale status error, never an unknown
write warning. All Preview/Confirm/Stop paths retain their existing explicit
owner interaction and no automatic repeat. No API scale, time limits or owner
challenge life settings are changed here.

The separate owner decision is **a two-hour setup window**. Design it with a
refresh of evidence before the final preview and fresh owner confirmation;
attestation payloads and owner confirmation digests are currently immutable.
Do not silently substitute a digest or extend the validity of stale policy or
reconciliation. This patch intentionally does not implement that protocol change.

## Verification and rollout criteria

- Offline V3 world tests show expired observation, absent final tick and unread
  reconciliation still refuse with **the original** `evidence_incomplete` code.
  A failed telemetry sink cannot change that result.
- Real in-memory writer HTTP service with synthetic RS256 identity proves the
  same request ID binds API, client and writer refusal events. Gateway and
  frontend tests check generated/forwarded UUIDs and no owner token leakage.
- Full suite and separate gateway/Node/TypeScript results accompany the patch.
  No Azure, Entra, Fal or end-to-end paid tests from this checkout.
- For a later approved deployment, use independent exact-patch review, pinned
  images, no changes to ledger tables, grants, schedule or traffic without
  separate owner approval. Verify actual ACA console sink delivery (including
  a refusal), trace join and cold-start UI read retry in a controlled rehearsal.
  No paid canary or Resume authorized by this code.
