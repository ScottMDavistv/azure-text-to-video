// Isolated destination access only, after a separately approved foundation.
// The disposable Key Vault canary role is separately previewed after its scope exists.
targetScope = 'resourceGroup'
param storageAccountName string
param registryName string
@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
param assignmentNames object
@minLength(36)
@maxLength(36)
param publisherAssignmentName string

func nonHex(value string) string => reduce(range(0, 16), value, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var isWindow = resourceGroup().name == 'rg-textvideo-r4-window' && empty(nonHex(runId))

module workloadGrants 'roles-private.bicep' = if (isWindow) {
  name: 'a18-workload-grants-${runId}'
  params: {
    storageAccountName: storageAccountName
    registryName: registryName
    runId: runId
    windowEndUtc: windowEndUtc
    assignmentNames: assignmentNames
  }
}

module publisherGrant 'a18-publisher-access.bicep' = if (isWindow) {
  name: 'a18-publisher-grant-${runId}'
  params: {
    registryName: registryName
    runId: runId
    publisherAssignmentName: publisherAssignmentName
  }
}
