# API-04: current project job HTTP contract

Source baseline: W30 integration `f771eeb4d54ec0f7a86a5ae3ae38317d791cc545`.
This is a compatibility record, not a proposal to enable features or change production responses.
Scope: the authenticated project Studio routes mounted on `main.app`, under
`/projects/{project_id}/jobs`. The legacy service-token `/jobs` routes are a
different contract and are not browser alternatives.

## Responses clients can observe now

| Public request | Success | Forbidden / missing | Conflict | Unavailable / outcome unknown |
| --- | --- | --- | --- | --- |
| `POST /projects/{project_id}/jobs` | **201** with job ID, status, trimmed prompt and creation time. An exact `operation_id` replay returns **201** with the prior ID and its **current** status; no new row or automatic queue. | **403** if scope or project access is denied; **401** if identity is missing/invalid. | **409** when a reused create operation does not match stored identity or content. No overwrite. | **503** includes table failure or unreadable/unverified replay result. A storage failure or lost response does not prove the write failed. A request without an operation ID has no server-side replay binding. |
| `POST /projects/{project_id}/jobs/{job_id}/queue` | **200** with ID, `status: "queued"`, and `dispatched`. A queued/sent row returns `dispatched: false` without a new send. The response's `queued` is not a fresh status read. | **403** for project denial; **404** for no accessible job after project authorization. | **409** for missing synthetic marker, invalid job/dispatch state, active lease or concurrent write conflict. | **503** for disabled dispatch, storage failure or explicit `Dispatch outcome uncertain; recovery required`. An uncertain lease write, send or confirmation is not proof of failure or permission to resend immediately. |
| `GET /projects/{project_id}/jobs/{job_id}` | **200** with the current job snapshot; a failed job uses fixed `error_type: "RenderFailed"`. | **403** for project denial; **404** for absent, wrong project or wrong creator, even when the caller is a member of the project. | No explicit **409** on this read path. | **503** for storage dependency or signing-key unavailability, or if the journey is disabled. No read error proves the job failed. |
| `GET /projects/{project_id}/jobs/{job_id}/video/metadata` and `…/video` | **200** metadata identifies the private route, MP4 type and verified byte count. The download streams via the authenticated API, pins the verified Blob ETag, and declares `private, no-store`. | **403** for project denial when downloads are enabled; **404** for hidden/missing job or missing completed file. | **409** before streaming for incomplete generation or unverified/changed artifact identity, version or evidence. | **503** if downloads are disabled or a dependency fails before streaming; **502** for invalid stored size and **413** above the delivery limit. A Blob failure after headers cannot become a new JSON **503**; the body may be incomplete, and the client must not use or save a partial video. |

Normal FastAPI HTTP errors here use a JSON `detail` field. Invalid request
syntax/body/path may also produce FastAPI **422** validation responses with a
structured `detail`; the create route explicitly rejects a whitespace-only
prompt. Disabling a feature or losing a dependency can produce **503** before
authorization checks that require that feature/dependency. This is not a promise
that any one status always takes precedence over every other fault.

**Overload is not a quota.** The project handlers do not implement a dedicated
**429**, an admission quota, or a `Retry-After` contract. The HTTP regression
fixture injects an upstream table/Blob-properties **429** with `Retry-After`;
the API returns a sanitized, route-specific **503** and does not forward the
header. That describes the tested application boundary. It does not predict
reverse-proxy behavior or test Azure SDK retries or service capacity.

## What the Studio does with these responses

- `secureJourney.mjs` does not display raw server details. A queue conflict maps
  to generic **409** wording; an unavailable service and an uncertain send both
  map to generic **503** wording. An unexpected **429** also maps to a generic
  failure. There is no typed overload response or machine-readable retry time.
- After a create is dispatched, **409** is currently grouped with unknown
  outcomes in the browser, even though this backend uses **409** for a
  deterministic operation conflict. The browser also treats **503** and a
  timeout/lost/malformed response as potentially unknown. The trusted server
  and browser classifications are intentionally recorded separately here; this
  work does not loosen the browser's conservative behavior.
- The Studio's one explicit in-session recovery uses the same account,
  project, operation ID and submitted prompt; recovery returns the job
  reference and does not auto-queue. Do not substitute a different ID or
  assume a reload resolves a lost result. The legacy no-operation-ID path
  should not be retried blindly.
- For a queue failure, check the known job's status before any explicit
  follow-up. `queued` alone does not differentiate pending, sending or sent.
  If the send remains ambiguous, use the approved operator recovery path;
  do not automate immediate queue POST retries. After streaming starts, the
  browser checks for a complete body against the authorized length before
  exposing a playback/download Blob URL.

## Verification and limits

- `backend/tests/test_api04_contract.py` exercises the actual mounted HTTP
  routes, real project-role decisions and real video resolver. It covers a
  malformed stored role across all five HTTP paths, sanitized upstream
  throttling, queue exception mapping without route-level retries, missing
  artifact ETag and invalid size before streaming, and a short body after
  a 200 response has already begun. The queue error tests inject the dispatcher
  boundary; they do not certify recovery, delivery or lease behavior.
- Existing `test_signed_project_http.py`, `test_create_operation_replay.py`
  and `test_project_video_journey.py` cover signed-token fixtures, route
  journey, create replay/conflict, lost create acknowledgement and successful
  conditional download; those scenarios are not reimplemented in API-04.
- Runtime was entirely offline with local doubles for external identity,
  Azure and queue. This does not accept live Entra, Azure Table/Blob/Queue
  behavior, hosted gateway overload, browser/transport handling of a real
  interrupted connection, or any new release, history endpoint or quota.
