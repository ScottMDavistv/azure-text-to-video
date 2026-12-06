// No cutover in this entry point. Run only after separately approved preview/apply.
targetScope = 'resourceGroup'
param storageAccountName string
param registryServer string
@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
param apiImage string
param workerImage string
param entraTenantId string
param apiClientId string

func nonHex(value string) string => reduce(range(0, 16), value, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var isWindow = resourceGroup().name == 'rg-textvideo-r4-window' && empty(nonHex(runId))

module api 'a18-api.bicep' = if (isWindow) {
  name: 'a18-dark-api-${runId}'
  params: {
    storageAccountName: storageAccountName
    registryServer: registryServer
    runId: runId
    windowEndUtc: windowEndUtc
    apiImage: apiImage
    entraTenantId: entraTenantId
    apiClientId: apiClientId
    ownerIngressIp: ''
    publishOwnerRoute: false
    intakePaused: true
  }
}

module worker 'synthetic-worker-job.bicep' = if (isWindow) {
  name: 'a18-dark-worker-${runId}'
  params: {
    storageAccountName: storageAccountName
    registryServer: registryServer
    a18RunId: runId
    windowEndUtc: windowEndUtc
    workerImage: workerImage
  }
}
