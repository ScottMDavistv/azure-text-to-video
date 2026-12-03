// Release 4 A18 (rebuild, D44): the private-network test window.
//
// Deploy at the WINDOW resource group (rg-textvideo-r4-window), which must not
// exist before the window opens. Everything this template creates lives in
// that one group, so teardown is: verify the group holds exactly the planned
// IDs, then delete the group (D44). Nothing in rg-textvideo-dev is created,
// changed or deleted by this template:
// - storage, Key Vault, the registry and Log Analytics are referenced
//   `existing` in rg-textvideo-dev, by pinned name (@allowed, R4-10);
// - public network access on those resources is switched by separate,
//   reversible owner steps (docs/release-4-private-network.md), never here;
// - role assignments at data scopes in rg-textvideo-dev are in
//   roles-private.bicep (their own approval, exact planned IDs).
// Every created name is fixed, including private endpoint NICs and the
// environment's infrastructure resource group, so scripts/a18_teardown_manifest.py
// can list every create by exact ID before any mutation (R4-01).
// D10: the registry must already be Premium when this deploys (separate owner
// step; restored to the snapshot SKU after the endpoint is gone; D29).

@description('Deployment location (eastus, same as the existing resources)')
@allowed(['eastus'])
param location string = 'eastus'

@description('Resource group that holds the existing, protected resources. Never modified by this template.')
@allowed(['rg-textvideo-dev'])
param sharedResourceGroupName string = 'rg-textvideo-dev'

@description('Existing storage account (Blob, Table, Queue)')
@allowed(['sttextvideo1794671698'])
param storageAccountName string = 'sttextvideo1794671698'

@description('Existing Key Vault')
@allowed(['kv-textvideo-1794671698'])
param keyVaultName string = 'kv-textvideo-1794671698'

@description('Existing container registry (must already be Premium when this deploys; D10)')
@allowed(['acrtextvideo1794671698'])
param registryName string = 'acrtextvideo1794671698'

@description('Existing Log Analytics workspace for the new environment')
@allowed(['log-textvideo-dev'])
param logAnalyticsName string = 'log-textvideo-dev'

@description('Owner client IPv4 address (Scott\'s public IP) allowed to reach the API ingress on 443. Must be one canonical IPv4 address (same check as backend-app.bicep). Empty or malformed deploys no ingress rule, so the API stays unreachable (fails closed).')
@maxLength(15)
param ownerIngressIp string = ''

@description('Hard end of this approved test window (UTC, YYYY-MM-DDTHH:MM:SSZ). Required (D29): tagged on every created resource; the owner window runner refuses a window that ends more than 24 h after it opens and tears down at this time.')
@minLength(20)
@maxLength(20)
param windowEndUtc string

var names = {
  vnet: 'vnet-textvideo-r4-window'
  natIp: 'pip-textvideo-r4-nat'
  nat: 'ng-textvideo-r4-window'
  environmentNsg: 'nsg-textvideo-r4-cae'
  endpointNsg: 'nsg-textvideo-r4-pe'
  environment: 'cae-textvideo-priv'
  // Platform-managed group the workload-profiles environment creates. It sits
  // outside the window group, so it is named here and verified gone after
  // the environment is deleted.
  environmentInfrastructureGroup: 'rg-textvideo-r4-window-infra'
  apiIdentity: 'id-textvideo-api-win'
  workerIdentity: 'id-textvideo-synthetic-worker'
}
var addressSpace = '10.40.0.0/16'
var environmentSubnetPrefix = '10.40.0.0/23'
var privateEndpointSubnetPrefix = '10.40.4.0/24'

var tags = {
  project: 'azure-text-to-video'
  environment: 'development'
  release: 'r4-a18'
  windowEndUtc: windowEndUtc
}

// Owner IP: exactly one canonical IPv4 address, identical to backend-app.bicep's
// check (verdict M5). parseCidr fails the deployment on a malformed address;
// a non-canonical one (leading zeros, mask, spaces) simply gets no rule.
var ownerIpForCheck = empty(ownerIngressIp) ? '192.0.2.1' : ownerIngressIp
var ownerIpIsV4Text = !contains(ownerIpForCheck, ':') && length(split(ownerIpForCheck, '.')) == 4
var ownerCidr = parseCidr(ownerIpIsV4Text ? '${ownerIpForCheck}/32' : '192.0.2.1/32')
var ownerIpValid = !empty(ownerIngressIp) && ownerIpIsV4Text && ownerCidr.network == ownerIngressIp && ownerCidr.cidr == 32

// Environment subnet rules. Platform exceptions are explicit (verdict M5) and
// the default AllowVnetInBound is overridden by an explicit deny, so the only
// inbound paths are: the owner on 443, Azure Load Balancer probes, and traffic
// between the environment's own nodes. Confirm the platform exceptions against
// the current Container Apps workload-profiles NSG guidance at the A18.3 preview.
var platformInboundRules = [
  {
    name: 'allow-azure-load-balancer'
    properties: {
      priority: 200
      direction: 'Inbound'
      access: 'Allow'
      protocol: '*'
      sourceAddressPrefix: 'AzureLoadBalancer'
      sourcePortRange: '*'
      destinationAddressPrefix: environmentSubnetPrefix
      destinationPortRange: '*'
    }
  }
  {
    name: 'allow-environment-internal'
    properties: {
      priority: 300
      direction: 'Inbound'
      access: 'Allow'
      protocol: '*'
      sourceAddressPrefix: environmentSubnetPrefix
      sourcePortRange: '*'
      destinationAddressPrefix: environmentSubnetPrefix
      destinationPortRange: '*'
    }
  }
  {
    name: 'deny-other-vnet-inbound'
    properties: {
      priority: 4000
      direction: 'Inbound'
      access: 'Deny'
      protocol: '*'
      sourceAddressPrefix: 'VirtualNetwork'
      sourcePortRange: '*'
      destinationAddressPrefix: '*'
      destinationPortRange: '*'
    }
  }
  {
    name: 'deny-all-other-inbound'
    properties: {
      priority: 4090
      direction: 'Inbound'
      access: 'Deny'
      protocol: '*'
      sourceAddressPrefix: '*'
      sourcePortRange: '*'
      destinationAddressPrefix: '*'
      destinationPortRange: '*'
    }
  }
]

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
  scope: resourceGroup(sharedResourceGroupName)
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
  scope: resourceGroup(sharedResourceGroupName)
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
  scope: resourceGroup(sharedResourceGroupName)
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: logAnalyticsName
  scope: resourceGroup(sharedResourceGroupName)
}

// Window-only identities (role lifecycle, verdict Q3). Fresh identities carry
// no inherited or legacy grants, so "effective roles == planned grants" is a
// complete least-privilege check, and the old API identity (the rollback
// target) is never given new access. Deleted with the window group; their
// grants in rg-textvideo-dev are removed by exact ID first.
resource apiIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.apiIdentity
  location: location
  tags: tags
}

resource workerIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.workerIdentity
  location: location
  tags: tags
}

// Outbound internet (Entra, Azure Monitor) leaves through one static IP, so
// egress is attributable. No Fal call is made from this environment in R4.
resource natIp 'Microsoft.Network/publicIPAddresses@2023-11-01' = {
  name: names.natIp
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}

resource nat 'Microsoft.Network/natGateways@2023-11-01' = {
  name: names.nat
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    idleTimeoutInMinutes: 4
    publicIpAddresses: [
      {
        id: natIp.id
      }
    ]
  }
}

resource environmentNsg 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: names.environmentNsg
  location: location
  tags: tags
  properties: {
    securityRules: concat(ownerIpValid ? [
      {
        name: 'allow-owner-https-ingress'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: '${ownerIngressIp}/32'
          sourcePortRange: '*'
          destinationAddressPrefix: environmentSubnetPrefix
          destinationPortRange: '443'
        }
      }
    ] : [], platformInboundRules)
  }
}

// Private endpoint subnet: only the VNet may reach the endpoints.
resource endpointNsg 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: names.endpointNsg
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-vnet-to-endpoints'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: 'VirtualNetwork'
          sourcePortRange: '*'
          destinationAddressPrefix: 'VirtualNetwork'
          destinationPortRange: '443'
        }
      }
      {
        name: 'deny-all-other-inbound'
        properties: {
          priority: 4000
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2023-11-01' = {
  name: names.vnet
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        addressSpace
      ]
    }
    subnets: [
      {
        name: 'snet-cae'
        properties: {
          addressPrefix: environmentSubnetPrefix
          delegations: [
            {
              name: 'containerapps'
              properties: {
                serviceName: 'Microsoft.App/environments'
              }
            }
          ]
          natGateway: {
            id: nat.id
          }
          networkSecurityGroup: {
            id: environmentNsg.id
          }
        }
      }
      {
        name: 'snet-pe'
        properties: {
          addressPrefix: privateEndpointSubnetPrefix
          privateEndpointNetworkPolicies: 'Enabled'
          networkSecurityGroup: {
            id: endpointNsg.id
          }
        }
      }
    ]
  }
}

// One private endpoint and one privatelink DNS zone per dependency, each
// verified separately. Zones are always new and live in the window group
// (D44), so no shared or pre-existing zone is ever adopted or re-tagged
// (R4-01). Only this window's VNet links to them.
var endpoints = [
  {
    name: 'blob'
    groupId: 'blob'
    #disable-next-line no-hardcoded-env-urls
    zone: 'privatelink.blob.core.windows.net' // public cloud only, same as the plan tool
    target: storage.id
  }
  {
    name: 'table'
    groupId: 'table'
    #disable-next-line no-hardcoded-env-urls
    zone: 'privatelink.table.core.windows.net' // public cloud only, same as the plan tool
    target: storage.id
  }
  {
    name: 'queue'
    groupId: 'queue'
    #disable-next-line no-hardcoded-env-urls
    zone: 'privatelink.queue.core.windows.net' // public cloud only, same as the plan tool
    target: storage.id
  }
  {
    name: 'vault'
    groupId: 'vault'
    zone: 'privatelink.vaultcore.azure.net'
    target: vault.id
  }
  {
    name: 'registry'
    groupId: 'registry'
    zone: 'privatelink.azurecr.io'
    target: registry.id
  }
]

resource zones 'Microsoft.Network/privateDnsZones@2020-06-01' = [for item in endpoints: {
  name: item.zone
  location: 'global'
  tags: tags
}]

resource zoneLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = [for (item, i) in endpoints: {
  parent: zones[i]
  name: 'link-${names.vnet}'
  location: 'global'
  tags: tags
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: vnet.id
    }
  }
}]

resource privateEndpoints 'Microsoft.Network/privateEndpoints@2023-11-01' = [for item in endpoints: {
  name: 'pe-textvideo-${item.name}'
  location: location
  tags: tags
  properties: {
    // Fixed NIC name, so the NIC is a planned exact ID (R4-01), not a
    // platform-generated one.
    customNetworkInterfaceName: 'nic-pe-textvideo-${item.name}'
    subnet: {
      id: vnet.properties.subnets[1].id
    }
    privateLinkServiceConnections: [
      {
        name: 'plsc-${item.name}'
        properties: {
          privateLinkServiceId: item.target
          groupIds: [
            item.groupId
          ]
        }
      }
    ]
  }
}]

resource zoneGroups 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-11-01' = [for (item, i) in endpoints: {
  parent: privateEndpoints[i]
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: replace(item.zone, '.', '-')
        properties: {
          privateDnsZoneId: zones[i].id
        }
      }
    ]
  }
  dependsOn: [
    zoneLinks
  ]
}]

// New workload-profiles environment in the VNet. External (not internal) so
// the API can keep an IP-restricted ingress for Scott's browser (D11); every
// backend dependency is reached through the private endpoints above.
resource privateEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: names.environment
  location: location
  tags: tags
  properties: {
    infrastructureResourceGroup: names.environmentInfrastructureGroup
    vnetConfiguration: {
      infrastructureSubnetId: vnet.properties.subnets[0].id
      internal: false
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

output privateEnvironmentId string = privateEnvironment.id
output natEgressIp string = natIp.properties.ipAddress
output ownerIngressRuleDeployed bool = ownerIpValid
output windowEndUtc string = windowEndUtc
output vnetId string = vnet.id
output apiIdentityId string = apiIdentity.id
output apiIdentityPrincipalId string = apiIdentity.properties.principalId
output workerIdentityId string = workerIdentity.id
output workerIdentityPrincipalId string = workerIdentity.properties.principalId
// R4-10: each endpoint's target as a full resource ID. The plan checker
// requires these to equal the pinned protected IDs exactly.
output privateEndpointTargets object = {
  blob: storage.id
  table: storage.id
  queue: storage.id
  vault: vault.id
  registry: registry.id
}
output environmentInfrastructureGroup string = names.environmentInfrastructureGroup
