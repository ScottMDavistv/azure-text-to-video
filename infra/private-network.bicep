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

@description('Owner client IPv4 address (Scott\'s public IP) allowed to reach the API ingress on 443. Required: empty deploys no ingress rule, so the API stays unreachable (fails closed).')
param ownerIngressIp string = ''

@description('VNet address space and subnets')
param vnetName string = 'vnet-textvideo-dev'
param addressSpace string = '10.40.0.0/16'
param environmentSubnetPrefix string = '10.40.0.0/23'
param privateEndpointSubnetPrefix string = '10.40.4.0/24'

var tags = {
  project: 'azure-text-to-video'
  environment: 'development'
  release: 'r4-a18'
}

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
    securityRules: empty(ownerIngressIp) ? [] : [
      {
        name: 'allow-owner-https-ingress'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: '${ownerIngressIp}/32'
          sourcePortRange: '*'
          destinationAddressPrefix: 'VirtualNetwork'
          destinationPortRange: '443'
        }
      }
    ]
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

resource zones 'Microsoft.Network/privateDnsZones@2020-06-01' = [for item in endpoints: {
  name: item.zone
  location: 'global'
  tags: tags
}]

resource zoneLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = [for (item, i) in endpoints: {
  parent: zones[i]
  name: 'link-${vnetName}'
  location: 'global'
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
