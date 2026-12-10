# Private ACR login evidence: routing and retention

This is an optional, separately approved operation, not a release gate or a
dependency of the main deployment. It cannot recreate earlier records or
prove a network denial when Azure did not log one.

## Routing

1. In a read-only approved inventory, pin the private registry and an existing
   private Log Analytics workspace in the same subscription. Confirm the
   registry has public access and admin credentials disabled, and the
   workspace's public query access is disabled. Verify the intended operator
   can query through the already approved private route. Do not change
   routing, workspace permissions, the registry firewall, or Azure Monitor
   Private Link to make this operation work.
2. Read the registry's diagnostic settings and available log categories.
   Require `ContainerRegistryLoginEvents`. Stop if another setting already
   routes it to that workspace; reuse it if it is already approved, rather
   than collecting twice. If the proposed name exists with different
   properties, HOLD. Never remove or overwrite other settings.
3. Compile and preview `infra/v43-private-acr-login-diagnostics.bicep` with
   both independently pinned resource IDs and `enableLoginDiagnostics=true`.
   Use Incremental deployment mode. Azure requires resource creation
   conditions to be known at deployment start, so the top-level template
   reads the actual registry and workspace properties and passes the
   result to one nested deployment, `v43-acr-login-…`. Only the exact
   nested deployment record and the exact new setting (or an unchanged
   matching setting) are allowed. HOLD if Azure cannot resolve the setting's
   scope or destination in the preview. Never deploy the nested template
   directly or substitute a manually entered policy result. Verify one
   named operator and recheck for concurrent edits before any separate
   apply approval. Confirm `configurationAccepted`, then read back the exact
   resource and destination, Dedicated mode and category. A false output
   is a HOLD, not proof of installation. With the flag off or either ID
   mismatched, the nested deployment is skipped. If the IDs match but
   security does not, there can be a nested deployment record with no
   diagnostic setting created. A missing runtime read also holds. An
   Incremental apply with the flag off does **not** delete an existing setting.

The definition routes only login events, not repository activities, metrics,
or all audit categories. It creates no workspace and grants no roles.
Ingestion, retention and querying can cost money; agree the scope and
budget before enabling.

## Retention on the exact table

1. Select the minimum needed for the investigation; start the discussion at
   **30 interactive days**. Read the exact `ContainerRegistryLoginEvents`
   table resource after Azure has created it. If it is absent, record
   **not yet observed**; do not create a replacement table or send a probe
   under the logging approval.
2. Save the readback locally. Pass that file, independently approved workspace
   ID, and minimum days to the offline planner. Its `plan` mode never connects
   to Azure. It accepts only the exact existing Analytics table. No change
   is needed if its interactive retention already meets the minimum. For a
   required increase, it prints only a table-specific PATCH body; it won't
   reduce interactive or total retention. Do not apply the preview itself.

   ```sh
   python -B scripts/v43_acr_login_retention.py plan acr-login-table-get.json \
     --approved-workspace "$APPROVED_WORKSPACE_ID" --minimum-days 30
   ```

3. Any increase requires separate approval. Read the table again immediately
   before issuing the documented table PATCH and compare the effective
   values with the approved preview. If drift or a conflicting writer is
   found, stop. Never PUT a partial Bicep declaration over a Microsoft table.
   Re-read after completion and use `verify` with the same parameters. Confirm
   the exact expected analytics and total days (the returned analytics and
   total must match the approved PATCH, if a PATCH was made), registry and
   workspace settings unchanged, and no broader access. Shortening or
   deleting anything is a separate explicit decision.

## Safe evidence retention

- Filter in the private workspace to the exact `_ResourceId` and UTC window.
  Use a known `CorrelationId` only if the records actually establish the
  request-ID mapping. Do not assume Azure logs all early OAuth denials.
- Save only sanitized counts, timestamps, corroborated request IDs and a
  reviewed reason code. Don't copy tokens, raw descriptions, client IPs,
  identities, or raw logs into GitHub, test receipts, or chat.
- If no event matches, report **no matching record in this window**, not
  “allowed” or “blocked.” Disabling a diagnostic setting stops collection;
  it doesn't erase records already retained in the workspace.

References: [ACR monitoring data](https://learn.microsoft.com/azure/container-registry/monitor-container-registry-reference),
[login events table](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/containerregistryloginevents),
[retention and safe PATCH](https://learn.microsoft.com/en-us/azure/azure-monitor/logs/data-retention-configure?tabs=api).
