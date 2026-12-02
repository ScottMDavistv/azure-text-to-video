// Release 4 A18: private Blob, Table, Queue and Key Vault access for the
// Studio/API/worker path, plus a new VNet-integrated Container Apps environment.
//
// Deploying this file is a separately approved Azure apply (what-if first). It
// creates NEW resources only. It does not change the existing environment
// (cae-textvideo-dev), the storage account or Key Vault settings, or any role:
// - an environment's network type can't be changed after creation, so the
//   private path uses a new workload-profiles environment;
// - storage and Key Vault public network access are switched off later by a
//   separate, reversible owner step (docs/release-4-private-network.md), so
//   this template never re-PUTs the existing accounts;
// - roles are in roles-private.bicep (their own approval).
// D10 (Scott, 2026-12-01): ACR gets a private endpoint. That needs the Premium
// SKU, which is switched by a separate owner command before this apply (and
// back to Basic after the test window, once the endpoint is removed; D29).

@description('Deployment location (eastus, same as the existing resources)')
param location string = resourceGroup().location

@description('Existing storage account (Blob, Table, Queue)')
param storageAccountName string = 'sttextvideo1794671698'

@description('Existing Key Vault')
param keyVaultName string = 'kv-textvideo-1794671698'

@description('Existing container registry (must already be Premium when this deploys; D10)')
param registryName string = 'acrtextvideo1794671698'

@description('Existing Log Analytics workspace for the new environment')
param logAnalyticsName string = 'log-textvideo-dev'

@description('New private environment name')
param privateEnvironmentName string = 'cae-textvideo-priv'

@description('Owner client IPv4 address (Scott\'s public IP) allowed to reach the API ingress on 443. Must be one canonical IPv4 address (same check as backend-app.bicep). Empty or malformed deploys no ingress rule, so the API stays unreachable (fails closed).')
@maxLength(15)
param ownerIngressIp string = ''

@description('Private DNS zones that already exist in this resource group before the window (from the owner pre-apply inventory, R4-01). They are referenced, never created, re-tagged or deleted.')
param preexistingDnsZones array = []

@description('Hard end of this approved test window (UTC, ISO 8601, e.g. 2026-12-03T23:00:00Z). Required (D29): tagged on every new resource; the owner window script tears down at this time whatever state the checks are in.')
@minLength(20)
@maxLength(20)
param windowEndUtc string

@description('VNet address space and subnets')
param vnetName string = 'vnet-textvideo-dev'
param addressSpace string = '10.40.0.0/16'
param environmentSubnetPrefix string = '10.40.0.0/23'
param privateEndpointSubnetPrefix string = '10.40.4.0/24'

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
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: logAnalyticsName
}

// Outbound internet (Entra, Azure Monitor, and later Fal) leaves through one
// static IP, so egress is attributable and can be allowlisted.
resource natIp 'Microsoft.Network/publicIPAddresses@2023-11-01' = {
  name: 'pip-textvideo-nat'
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
  name: 'ng-textvideo-dev'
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

// Environment subnet. An external workload-profiles environment receives
// ingress on nodes in this subnet, so the owner's IP must be allowed on 443;
// the default DenyAllInBound blocks everyone else. The API's own
// ipSecurityRestrictions (backend-app.bicep, D11) apply on top. Default rules
// keep AzureLoadBalancer inbound and all outbound (NAT) working.
resource environmentNsg 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: 'nsg-textvideo-cae'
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
  name: 'nsg-textvideo-pe'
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
  name: vnetName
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

// One private endpoint and one privatelink DNS zone per dependency. Each is
// verified separately (Blob passing proves nothing for Table, Queue or Vault).
var endpoints = [
  {
    name: 'blob'
    groupId: 'blob'
    zone: 'privatelink.blob.${environment().suffixes.storage}'
    target: storage.id
  }
  {
    name: 'table'
    groupId: 'table'
    zone: 'privatelink.table.${environment().suffixes.storage}'
    target: storage.id
  }
  {
    name: 'queue'
    groupId: 'queue'
    zone: 'privatelink.queue.${environment().suffixes.storage}'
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

// Re-review R4-01: a zone that already exists before the window is never
// declared (so never adopted, re-tagged or reported as created); only zones
// absent from the owner's pre-apply inventory are created by this template.
resource zones 'Microsoft.Network/privateDnsZones@2020-06-01' = [for item in endpoints: if (!contains(preexistingDnsZones, item.zone)) {
  name: item.zone
  location: 'global'
  tags: tags
}]

// The VNet link is always new (named for this window's VNet) and is created
// under either a new or a pre-existing zone.
resource zoneLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = [for (item, i) in endpoints: {
  name: '${item.zone}/link-${vnetName}'
  location: 'global'
  tags: tags
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: vnet.id
    }
  }
  dependsOn: [
    zones
  ]
}]

resource privateEndpoints 'Microsoft.Network/privateEndpoints@2023-11-01' = [for item in endpoints: {
  name: 'pe-textvideo-${item.name}'
  location: location
  tags: tags
  properties: {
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
          privateDnsZoneId: resourceId('Microsoft.Network/privateDnsZones', item.zone)
        }
      }
    ]
  }
  // Pre-review M-1: resourceId() carries no implicit dependency, so wait for
  // the zone (when this window creates it) and its VNet link explicitly.
  dependsOn: [
    zones
    zoneLinks
  ]
}]

// New workload-profiles environment in the VNet. External (not internal) so
// the API can keep an IP-restricted ingress for Scott's browser (D11); every
// backend dependency is reached through the private endpoints above.
resource privateEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: privateEnvironmentName
  location: location
  tags: tags
  properties: {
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

output privateEnvironmentName string = privateEnvironment.name
output natEgressIp string = natIp.properties.ipAddress
output privateEndpointNames array = [for (item, i) in endpoints: privateEndpoints[i].name]
output privateDnsZones array = [for item in endpoints: item.zone]
output ownerIngressRuleDeployed bool = ownerIpValid
output windowEndUtc string = windowEndUtc
// Exact IDs of everything this template creates (verdict H2/H3): the window
// teardown deletes only these IDs, and never the storage account, its
// evidence container, the vault, the registry or the old environment.
output createdResourceIds array = [
  natIp.id
  nat.id
  environmentNsg.id
  endpointNsg.id
  vnet.id
  privateEnvironment.id
]
output createdPrivateEndpointIds array = [for (item, i) in endpoints: privateEndpoints[i].id]
output createdPrivateDnsZoneIds array = [for item in filter(endpoints, e => !contains(preexistingDnsZones, e.zone)): resourceId('Microsoft.Network/privateDnsZones', item.zone)]
output createdDnsZoneLinkIds array = [for item in endpoints: resourceId('Microsoft.Network/privateDnsZones/virtualNetworkLinks', item.zone, 'link-${vnetName}')]
output preexistingDnsZoneIds array = [for zone in preexistingDnsZones: resourceId('Microsoft.Network/privateDnsZones', zone)]
output protectedResourceIds array = [
  storage.id
  vault.id
  registry.id
  logAnalytics.id
]
