# v4.3 outside-network source: offline foundation only

**Nothing deployed.** This is separate from draft PR #113. The candidate is
intentionally dark. It defines ordinary network infrastructure only, and
is off by default. It cannot create a resource group, job, identity, secret,
role assignment, public app endpoint, peering, or private DNS link.
No template here authorizes an Azure deployment.

## What a future, separately authorized preview would contain

| Component | Reason |
| --- | --- |
| New explicitly named outside test resource group | Target must match the approved subscription and run; working 4.1, the inside A18 group, and both managed groups are excluded. The group must be independently confirmed absent before creation. |
| One outside VNet and one delegated /27 subnet | Independent placement, not peered to A18, no private-zone links. Confirm address range and effective routes from the actual Azure control plane before use. |
| One Standard outbound NAT gateway and one static public IPv4 address | Stable outside egress for evidence; implicit outbound access is disabled. This public IP is for egress, not app ingress. |
| One internal Consumption Container Apps environment | Same job execution model as inside A18 but with a separate network. No apps, listeners, jobs, or identity attachments included. Read back the automatically created infrastructure group for cost and closeout. |

If the same identity gets a valid denial from outside while succeeding through
the inside path, the comparison isolates the network path. For wrong-identity
checks we keep approved pinned denial jobs, including the actual API identity
for the Vault denial. The outside environment cannot pull its diagnostic image
from the private A18 registry. Preview a digest-pinned image with a temporary,
restricted pull credential on the separate development staging path, closed
after use. No change to A18 access rules. An ACR denial before an exact manifest
request is evidence of network blocking, not a manifest-specific denial.

## Cost model (USD; no quote or authority to spend)

- **Outside added fixed meters:** a Standard NAT Gateway alone at Microsoft's
  illustrative $0.045/hour is about $0.09 for two billable hours, or $1.08
  if accidentally left a day. That is not the total. Add NAT data processing,
  outbound bandwidth, its public IP, and the Container Apps platform-managed
  IP/load balancer meters once confirmed by preview. Billing time runs from
  provisioning through verified removal, not just the scheduled test.
- **Outside added usage:** active Consumption job CPU/GiB seconds, diagnostic
  log ingestion and retention if configured, and image storage/transfer on
  the separately approved bootstrap path. No charge for inactive Consumption
  job execution itself; don't assume the subscription's free grant is unused
  or that idle network infrastructure is free.
- **Existing A18 baseline is separate:** already retained private registry,
  endpoint/NAT/network costs continue if the resources are not removed. No
  teardown until video preservation and separate deletion scope are verified.

References: [Container Apps virtual networking](https://learn.microsoft.com/en-us/azure/container-apps/custom-virtual-networks);
[Container Apps billing](https://learn.microsoft.com/azure/container-apps/billing);
[Azure NAT Gateway pricing](https://azure.microsoft.com/en-us/pricing/details/azure-nat-gateway/);
[Microsoft NAT rate example](https://learn.microsoft.com/en-us/answers/a/12772561).
An exact East US total and account-specific rates are not verified. Obtain the
current meter quote with an exact preview before a separate staging approval.

## Offline verification

Bicep 0.48.1 compiled the template to ARM JSON. Included snapshot is synthetic
only. Tests evaluate a synthetic subscription/group via Bicep snapshot;
false/default switch, old/dev/platform/lookalike group, wrong/missing
subscription, and malformed run ID all produce zero resources. This does not
verify actual Azure capacity, quotas, policy, effective routes or pricing.

No live start until a reviewed launcher can identify the execution that the
first request accepted and every topology/configuration check is verified.
