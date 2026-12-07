// A18 publisher job definition. No trigger is dispatched by this template.
// A separate approved staging plan must provide the pinned tool image and scoped secrets.
targetScope = 'resourceGroup'

param location string = resourceGroup().location

@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
@minLength(20)
@maxLength(20)
param stopForwardAtUtc string

param stagePublisher bool = false
param sourceRegistryName string
param destinationRegistryName string
@minLength(64)
@maxLength(64)
param publisherDigestHex string
@minLength(64)
@maxLength(64)
param apiDigestHex string
@minLength(64)
@maxLength(64)
param workerDigestHex string
@minLength(64)
@maxLength(64)
param releaseSha256 string

@secure()
@minLength(1)
param bootstrapPullPassword string
@secure()
@minLength(1)
param workloadReadAuthFile string

func stripAllowed(value string, alphabet string) string => reduce(range(0, length(alphabet)), value, (acc, i) => replace(acc, substring(alphabet, i, 1), ''))
func validName(value string) bool => length(value) >= 5 && length(value) <= 50 && empty(stripAllowed(value, 'abcdefghijklmnopqrstuvwxyz0123456789'))
func validDigest(value string) bool => length(value) == 64 && empty(stripAllowed(value, '0123456789abcdef'))

var isWindow = resourceGroup().name == 'rg-textvideo-r4-window'
var scopeOk = validName(sourceRegistryName) && validName(destinationRegistryName) && sourceRegistryName != destinationRegistryName
var pinsOk = validDigest(publisherDigestHex) && validDigest(apiDigestHex) && validDigest(workerDigestHex) && validDigest(releaseSha256) && length(union([publisherDigestHex, apiDigestHex, workerDigestHex], [])) == 3
var createsJob = isWindow && stagePublisher && scopeOk && length(runId) == 12 && empty(stripAllowed(runId, '0123456789abcdef')) && pinsOk
var sourceServer = '${sourceRegistryName}.azurecr.io'
var destinationServer = '${destinationRegistryName}.azurecr.io'
var bootstrapSecretRef = 'staging-tool-pull'
var workloadSecretRef = 'staging-workload-read'

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: 'cae-textvideo-priv'
}
resource publisher 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-textvideo-a18-publisher'
}

resource job 'Microsoft.App/jobs@2025-07-01' = if (createsJob) {
  name: 'job-v43-pub-${take(releaseSha256, 16)}'
  location: location
  tags: {
    release: 'r4-a18'
    a18Run: runId
    windowEndUtc: windowEndUtc
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${publisher.id}': {}
    }
  }
  properties: {
    environmentId: runtimeEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 900
      replicaRetryLimit: 0
      identitySettings: [{ identity: publisher.id, lifecycle: 'Main' }]
      registries: [{
        server: sourceServer
        username: 'a18-${runId}-tool-pull'
        passwordSecretRef: bootstrapSecretRef
      }]
      secrets: [
        { name: bootstrapSecretRef, value: bootstrapPullPassword }
        { name: workloadSecretRef, value: workloadReadAuthFile }
      ]
    }
    template: {
      containers: [{
        name: 'publisher'
        image: '${sourceServer}/v43/${runId}/publisher@sha256:${publisherDigestHex}'
        args: [
          '--run-id'
          runId
          '--release-sha256'
          releaseSha256
          '--stop-forward-at-utc'
          stopForwardAtUtc
          '--source-server'
          sourceServer
          '--destination-server'
          destinationServer
          '--source-authfile'
          '/run/publisher/source'
          '--api-digest'
          'sha256:${apiDigestHex}'
          '--worker-digest'
          'sha256:${workerDigestHex}'
        ]
        env: [{ name: 'AZURE_CLIENT_ID', value: publisher.properties.clientId }]
        volumeMounts: [{ volumeName: 'source-auth', mountPath: '/run/publisher' }]
        resources: { cpu: json('0.5'), memory: '1Gi' }
      }]
      volumes: [{
        name: 'source-auth'
        storageType: 'Secret'
        secrets: [{ secretRef: workloadSecretRef, path: 'source' }]
      }]
    }
  }
}

output publisherWillBeCreated bool = createsJob
output publisherJobId string = createsJob ? job!.id : ''
