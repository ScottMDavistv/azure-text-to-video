// Offline candidate only. A future approved preview targets a new empty group.
// This template cannot create that group, attach identities, define jobs,
// open the A18 targets, or alter the existing inside environment.
targetScope = 'resourceGroup'

@allowed(['eastus'])
param location string = 'eastus'

@minLength(12)
@maxLength(12)
param runId string

@minLength(20)
@maxLength(20)
param windowEndUtc string

@minLength(0)
@maxLength(36)
param exactSubscriptionId string = ''

param stageOutside bool = false

func nonHex(value string) string => reduce(range(0, 16), value, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))

var expectedGroup = 'rg-textvideo-r43-outside-${runId}'
var platformGroup = '${expectedGroup}-infra'
var prefix = 'v43-out-${runId}'
var eligible = stageOutside && length(runId) == 12 && empty(nonHex(runId)) && toLower(resourceGroup().name) == expectedGroup && !empty(exactSubscriptionId) && toLower(subscription().subscriptionId) == toLower(exactSubscriptionId)

var tags = {
  release: 'v4.3'
  purpose: 'outside-path-test'
  a18Run: runId
  windowEndUtc: windowEndUtc
}

resource egressIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = if (eligible) {
  name: 'pip-${prefix}'
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
    publicIPAddressVersion: 'IPv4'
  }
}

resource egress 'Microsoft.Network/natGateways@2024-05-01' = if (eligible) {
  name: 'nat-${prefix}'
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    idleTimeoutInMinutes: 4
    publicIpAddresses: [
      {
        id: egressIp.id
      }
    ]
  }
}

resource outsideVnet 'Microsoft.Network/virtualNetworks@2024-05-01' = if (eligible) {
  name: 'vnet-${prefix}'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        '10.97.0.0/24'
      ]
    }
    subnets: [
      {
        name: 'snet-cae'
        properties: {
          addressPrefix: '10.97.0.0/27'
          defaultOutboundAccess: false
          delegations: [
            {
              name: 'containerapps'
              properties: {
                serviceName: 'Microsoft.App/environments'
              }
            }
          ]
          natGateway: {
            id: egress.id
          }
        }
      }
    ]
  }
}

var subnetId = resourceId('Microsoft.Network/virtualNetworks/subnets', 'vnet-${prefix}', 'snet-cae')
resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = if (eligible) {
  name: 'cae-${prefix}'
  location: location
  tags: tags
  dependsOn: [
    outsideVnet
  ]
  properties: {
    infrastructureResourceGroup: platformGroup
    vnetConfiguration: {
      infrastructureSubnetId: subnetId
      internal: true
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
  }
}

output outsideEnvironmentId string = eligible ? environment!.id : ''
output outsideSubnetId string = eligible ? subnetId : ''
output egressIpResourceId string = eligible ? egressIp!.id : ''
output platformResourceGroupName string = eligible ? platformGroup : ''
