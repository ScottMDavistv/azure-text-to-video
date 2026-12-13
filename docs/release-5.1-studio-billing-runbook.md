# Release 5.1: Studio billing cards

**Scope:** Fal prepaid credits and Azure subscription month-to-date spend. This is a read-only reporting feature. It cannot quote, reserve, submit, retry, settle, top up, or alter a budget. A billing figure is not an approval to render. Admin is the sole deployment approver.

## What the two numbers mean

| Card | Source | What Studio displays |
| --- | --- | --- |
| Fal credit remaining | [Fal Account Billing](https://fal.ai/docs/platform-apis/v1/account/billing), GET with `expand=credits` | Remaining USD credits for the exact configured Fal account, plus last-checked time. Not project budget or an estimate. |
| Azure spend this month | [Azure Cost Management Query](https://learn.microsoft.com/en-us/rest/api/cost-management/query/usage?view=rest-cost-management-2025-03-01), subscription scope | Actual pre-tax USD spend for UTC calendar month-to-date, labeled Dev or Production; not a final invoice. Azure usage can post late. |

A published zero is a number. A missing or denied feed, unsupported currency, an unverified account, or an empty or partial Azure query is **Unavailable**, not zero. After a transient failure, a recently saved observation remains labeled with its original check time; it is marked stale after 30 minutes (Fal) or 26 hours (Azure), and hidden after 24 or 48 hours respectively. Prior-month Azure snapshots are hidden immediately when the UTC month rolls over.

## Roles and data path

```
Fal read-only collector -> private environment-specific snapshot / fal.json
Azure cost collector    -> private environment-specific snapshot / azure.json
                                     |
              signed-in billing reader <- owner-bound gateway <- Studio
```

The scheduled jobs write only short sanitized observations and create-only slot markers into the dedicated container. The user-facing API reads those observations only, never the billing endpoints. The gateway and API independently pin the environment, Fal account, and subscription. The server authorizes the exact tenant and designated reader object ID and separately checks the bound project's current membership. The browser uses the existing Entra token for the Studio API, not provider credentials. Do not extend the gateway to arbitrary paths or expose this data to general project members.

| Identity | Required read access | Explicit exclusions |
| --- | --- | --- |
| Fal credit collector MI | Get the pinned version of `studio-fal-credit-reader-dev` (or `studio-fal-credit-reader-production`) from the approved dedicated vault. Pull the exact billing image. | No settlement or render keys, no Azure Cost Management grant. No Fal key that can submit, purchase, or manage billing. |
| Azure cost collector MI | [Cost Management Reader](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/understand-work-scopes) on the one target subscription. Pull the exact billing image. | No Key Vault grant or Fal credential; no Azure resource, budget or role writes. |
| Both collectors, scoped separately | Data read/write only for their own snapshot and own `slots/<source>/` prefix in the private snapshot container. | No delete, shared key, public access or user-video/ledger storage. |
| Studio API billing reader MI | Blob data read-only on the private snapshot container. | No snapshot writes, Key Vault read or Cost Management grant. |
| Human Studio billing reader | Specific Entra tenant/object ID, valid Studio sign-in and current read membership in the bound project. On the owner-only gateway, the bound owner must be this same user. | The human account does not need provider keys or subscription roles to view the cards. |

For the Fal API, use a distinct key scoped only to `billing:usage:read` when supported. Do not reuse the settlement keys or enable broad key presets. Verify the scope before deploying. Do not put keys in chat, browser code, logs, files, deployment parameters or image layers. Key Vault stores the provider key; only the Fal collector receives its pinned reference. This is separate from the settlement-only vault access in earlier releases.

## Stage first, then connect

1. **Read-only Dev preflight.** Confirm the exact existing Dev subscription, tenant, private resource group, Container Apps environment (Consumption), registry, approved Dev Fal account name, active project and billing reader. Confirm whether that subscription exposes actual cost data. Identify the private storage/vault paths and verify the cost window; do not fetch secret values. Enable or grant nothing in this step.
2. **Build after approval.** Build the backend API, durable gateway and `backend/Dockerfile.billing` collector images locally. Pin and record all three digests; the separate collector image does not contain API, render or settlement code. For the durable Studio build, use its existing Studio build flags plus `VITE_ENABLE_LONG_VIDEO_DRAFT=true`, `VITE_ENABLE_STUDIO_BILLING_READS=true`, `VITE_STUDIO_BILLING_ENV=dev`; keep the existing hostname and Entra configuration. Do not set quote-approval or paid flags just to show billing.
3. **Grant and stage after separate approval.** Create or select a dedicated private `studio-billing-dev` snapshot container outside output/ledger storage. Confirm blob and vault private DNS, allowed egress for the Fal collector to `api.fal.ai`, and the Azure collector to `management.azure.com`. Scope all grants as above; leave deployment and intake closed. The incremental Bicep module `infra/v51-studio-billing-jobs.bicep` uses existing infrastructure and identities in the approved resource group. A false `scopeAndPinsMatched` is a stop, not a successful stage. Both job definitions are **manual / check-only** by default; no secret or role grants are created by the template. Confirm the two identity IDs differ and that the assigned ARM subscription is Dev in the job read-back. Each job has zero platform retries and a 90-second timeout.
4. **Read-only smoke after separately approving live checks.** Check each job's environment and image digest. Run the approved collector lane(s) once, and verify sanitized stored snapshot/account/subscription/period. One Azure observation slot is allowed per UTC day, Fal at most once per 15-minute slot. Azure Cost Management advises a daily rather than per-browser refresh ([reference](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/manage-automation)). A duplicate start does not requery; a held marker is not deleted to retry. Add lifecycle expiration for slot markers only after the deployment retention review. No credentials, amounts or upstream response bodies go into collector logs.
5. **Read back Studio.** Set backend `ENABLE_STUDIO_BILLING_READS=true` and gateway `STUDIO_ENABLE_BILLING_READS=true` only for the approved Dev revision. Set the same `STUDIO_BILLING_ENV`, `STUDIO_BILLING_FAL_ACCOUNT`, and `STUDIO_BILLING_AZURE_SUBSCRIPTION` in both. Backend additionally takes `STUDIO_BILLING_PROJECT_ID`, `STUDIO_BILLING_STORAGE_ACCOUNT`, `STUDIO_BILLING_READER_CLIENT_ID` (managed identity), `STUDIO_BILLING_READER_TENANT_ID` and `STUDIO_BILLING_READER_OBJECT_ID` (human reader). Compare amounts and check times against the approved dashboards. Confirm no access when signed out, when signed in as a nonmember, or from the false origin. Confirm a reload reads snapshots, not Fal/ARM; verify no spend/reservation changes or renders. When a feed is unavailable, record the missing evidence; do not mark a live pass.
6. **Ongoing refresh and Production are separate approval steps.** `collectFal` and `collectAzure` switch the respective job lanes to scheduler mode after validation. Use separately pinned Production account/key, subscription, container and scopes. Do not reuse Dev identity or snapshots. If a scope, cost or credentials aren't verified, hold that lane. Rollback turns off the two collector schedules and read flags; no job or ledger mutation and no deletion required.
