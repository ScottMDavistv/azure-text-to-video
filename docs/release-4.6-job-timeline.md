# Release 4.6 job telemetry

This candidate combines the R165 worker startup patch and the R168 job
timeline. It is designed for the hosted path only. It does not change 4.1,
enable Fal, open intake, disable rollback, grant access, or change when a
job or charge is considered complete. Diagnostics are not execution
authorization, billing evidence, or a replacement for the durable ledger.

## What the events mean

| Producer | Events and authority |
| --- | --- |
| Durable gateway and private API | Exact Studio intake, draft, confirm, queue, and delivery request observations; API settlement requests. A server-generated gateway trace ID follows forwarded mutations. The API records a Job ID only after a known authorized operation; before that, use the request ID. Job ID, not an arbitrary incoming trace header, is the durable job join. |
| Dispatch | Requested and accepted refer to the application queue send, not an Azure worker start. An ambiguous send remains unknown and is not retried by this patch. |
| Azure | Platform system events are captured separately; an exact independent ARM receipt is required to label Azure start and bind its system rows. Name prefixes, timing, an environment label, and a replica guess are not proof. The built-in ARM start action does not receive an application trace ID. |
| Render worker and Fal | Started and ready are separate. Provider acceptance is emitted only after an authorized, bound submission ledger read; provider completion requires the matching provider status. Artifact verification is separate and does not close the job. The check-mode R165 events are never paid render readiness. |
| Synthetic worker | Started, ready, Fal and settlement not applicable, artifact verified, and a confirmed terminal result. Storage uncertainty does not become a failed render. |
| Settlement and delivery | The settlement worker reports started, settled, held, or unknown; job completion follows confirmed settlement. A delivery event means the application completed sending the response, not that the client received, watched, or saved the video. |

The timeline is versioned and allowlisted. No raw exceptions, prompts, credentials,
signed URLs, provider bodies, or actor/project identities are logged. Each
execution has an observation attempt ID; reading a previously confirmed
provider record is not another provider submission. Emitters perform one
bounded non-blocking write to an anonymous stderr pipe and do not retry
when unavailable. The hosted paid worker still emits exactly one stdout
receipt. Silence is not a success signal.

## Configuration and verification order

1. Confirm the exact candidate images and the approved environment and dedicated
   workspace IDs. Reuse the existing Azure Monitor destination on the private
   hosted environment. Verify the workspace has restricted access, approved
   retention/cost and no pre-existing console route that would export raw logs
   elsewhere. Do not enable broad diagnostic collection to look for old logs.
2. Configure workspace ingestion transformations for the Dedicated tables
   using `infra/v46-job-timeline-console-transform.kql` and
   `infra/v46-job-timeline-system-transform.kql`. Preview with positive and
   hostile fixture lines; verify the filtered destinations and exact transform
   readback before setting `ingestionTransformsVerified=true`. Never substitute
   query-time filtering for this ingestion check. The route template does not
   create or update either the workspace or its transformation rules. See
   [Azure Container Apps logging](https://learn.microsoft.com/azure/container-apps/log-options)
   and the [console](https://learn.microsoft.com/azure/azure-monitor/reference/tables/containerappconsolelogs)
   and [system](https://learn.microsoft.com/azure/azure-monitor/reference/tables/containerappsystemlogs)
   table schemas.

   **Timestamp regression:** Azure can parse an ISO timestamp as a datetime
   and render it with a seventh fractional digit. The console transform
   strips only a seventh trailing zero from a typed UTC datetime before the
   existing validation; it does not pass free text or expand the event schema.
   Use the Azure Monitor transformation dialect (for example, `pack` and
   `parse_json("null")`), not the full query-language dialect.

   With the workspace disconnected, preview the exact rules using synthetic
   rows. The console preview should keep a gateway event with microseconds
   and a check-worker event with whole-second UTC; it should reject the same
   event on stdout, a wrong container, a wrong environment, and unstructured
   stderr. Confirm prompt and free-text reason fields are not exported, and
   worker execution and replica are explicit nulls. For system rows, confirm
   a known reason survives, an unknown reason becomes `Unclassified`, a
   foreign environment row is rejected, and raw messages are empty. A query
   preview proves the rule logic, not live delivery; confirm one scoped
   no-write event through the active diagnostic route before the full trace.
3. Under separate authorization, stage the opt-in diagnostics setting by
   `infra/v46-job-timeline-monitor.bicep` (do not apply the child directly)
   and enable `r168JobTimelineEnabled` on the exact approved gateway, API and
   worker templates. Leave business permissions, intake, paid flags, roles,
   and 4.1 as they were. R165 remains a separate render-worker setting.
4. Use `infra/v46-job-timeline-query.kql` with the full scope and an exact Job
   ID or ingress ID. App events are held to job/request correlation. Do not use
   the optional Azure execution inputs unless an independently verified ARM
   receipt associates that execution with the job. On the existing generic
   synthetic worker, a start receipt alone doesn't name the queued Studio job;
   the start stays unbound until there is defensible platform evidence.
   To include platform events, also set `verifiedAzureJobName` to the parent
   Container Apps job name and `verifiedReplicaName` to the exact replica
   independently verified by ARM for that execution. Azure Monitor's `JobName`
   is the parent job, not an execution. Only rows matching the environment,
   parent job and replica, at or after the verified start, are included. Rows
   without that replica are not used. The query reports platform evidence as
   `unavailable` with `missing_verified_binding` or `no_exact_platform_rows`;
   neither means the job did not run. Request-only lookups remain app-only.
5. Run the OBS-01 successful synthetic and OBS-02 rejected/held acceptance cases
   on separately approved hosted scope. Check the dedicated tables, trace
   gaps/redaction, exact receipt preservation, source-vs-ingestion timestamps
   and persisted settlement evidence. Local OBS-03 fixture tests prove the
   no-retry and failure-isolation behavior only. Azure transport, transforms,
   platform metadata and ingestion timing require live verification. Keep 4.1
   available until an independently verified hosted rollback replaces it.

To roll back telemetry: approved deployment can turn the opt-in flags off
and remove only the scoped diagnostics setting it created. No provider retry,
job state mutation, workspace deletion or change to 4.1 is implied.
