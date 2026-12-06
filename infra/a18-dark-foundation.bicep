// Separate subscription-scoped entry point for the dark foundation preview.
// No publisher job, workload, owner ingress, role assignment, or secrets.
targetScope = 'subscription'

@allowed(['eastus'])
param location string = 'eastus'

@minLength(12)
@maxLength(12)
param runId string

@minLength(20)
@maxLength(20)
param windowEndUtc string

@minLength(3)
@maxLength(24)
param storageAccountName string

@minLength(3)
@maxLength(24)
param vaultName string

@minLength(5)
@maxLength(50)
param registryName string

// Names and end time must also match the independently approved target, plan
// and read-only inventory. This source can neither prove absence nor authorize apply.
func nonHex(value string) string => reduce(range(0, 16), value, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var planIsEligible = length(runId) == 12 && empty(nonHex(runId))

resource window 'Microsoft.Resources/resourceGroups@2024-03-01' = if (planIsEligible) {
  name: 'rg-textvideo-r4-window'
  location: location
  tags: {
    release: 'r4-a18'
    a18Run: runId
    windowEndUtc: windowEndUtc
  }
}

module isolatedData 'a18-window-data.bicep' = if (planIsEligible) {
  name: 'a18-data-${runId}'
  scope: window
  params: {
    location: location
    runId: runId
    windowEndUtc: windowEndUtc
    storageAccountName: storageAccountName
    vaultName: vaultName
    registryName: registryName
  }
}

module isolatedNetwork 'private-network.bicep' = if (planIsEligible) {
  name: 'a18-network-${runId}'
  scope: window
  dependsOn: [ isolatedData ]
  params: {
    location: location
    runId: runId
    windowEndUtc: windowEndUtc
    storageAccountName: storageAccountName
    keyVaultName: vaultName
    registryName: registryName
    ownerIngressIp: ''
  }
}

output windowGroupId string = planIsEligible ? window!.id : ''
output ownerIngressEnabled bool = false
