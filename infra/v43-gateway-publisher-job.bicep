// Release 4.3 gateway-only publisher job. Default off. No trigger is dispatched by this template.
// One fresh manual job copies exactly one pinned gateway manifest to one fixed tag, once.
// The helper image, tokens and destination grant are separately approved; see
// docs/release-4.3-gateway-publisher.md and scripts/v43_gateway_publish_plan.py.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param stagePublisher bool = false
@minLength(12)
@maxLength(12)
param runId string
@minLength(64)
@maxLength(64)
param planSha256 string
@minLength(20)
@maxLength(20)
param stopForwardAtUtc string
param stagingRegistryName string
param destinationRegistryName string
@minLength(64)
@maxLength(64)
param helperDigestHex string
@minLength(64)
@maxLength(64)
param gatewayDigestHex string
@minLength(7)
@maxLength(40)
param gatewayTag string

@secure()
@minLength(1)
param toolPullPassword string
@secure()
@minLength(1)
param sourceReadAuthFile string

func stripAllowed(value string, alphabet string) string => reduce(range(0, length(alphabet)), value, (acc, i) => replace(acc, substring(alphabet, i, 1), ''))
func validName(value string) bool => length(value) >= 5 && length(value) <= 50 && empty(stripAllowed(value, 'abcdefghijklmnopqrstuvwxyz0123456789'))
func hex(value string) bool => empty(stripAllowed(value, '0123456789abcdef'))

var isWindow = resourceGroup().name == 'rg-textvideo-r4-window'
var scopeOk = validName(stagingRegistryName) && validName(destinationRegistryName) && stagingRegistryName != destinationRegistryName
var pinsOk = hex(runId) && hex(planSha256) && hex(helperDigestHex) && hex(gatewayDigestHex) && hex(gatewayTag) && helperDigestHex != gatewayDigestHex
var createsJob = isWindow && stagePublisher && scopeOk && pinsOk
var sourceServer = '${stagingRegistryName}.azurecr.io'
var destinationServer = '${destinationRegistryName}.azurecr.io'
var jobName = 'job-v43-gwpub-${runId}'
var toolPullSecretRef = 'gw-tool-pull'
var sourceReadSecretRef = 'gw-source-read'

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: 'cae-textvideo-priv'
}
resource publisher 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-textvideo-v43-gw-publisher'
}

resource job 'Microsoft.App/jobs@2025-07-01' = if (createsJob) {
  name: jobName
  location: location
  tags: {
    release: 'v4.3'
    purpose: 'gateway-image-publish'
    gatewayPublishRun: runId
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
        username: 'v43gw-${runId}-tool-pull'
        passwordSecretRef: toolPullSecretRef
      }]
      secrets: [
        { name: toolPullSecretRef, value: toolPullPassword }
        { name: sourceReadSecretRef, value: sourceReadAuthFile }
      ]
    }
    template: {
      containers: [{
        name: 'publisher'
        image: '${sourceServer}/v43/gateway-publisher@sha256:${helperDigestHex}'
        args: [
          'gateway'
          '--run-id'
          runId
          '--plan-sha256'
          planSha256
          '--stop-forward-at-utc'
          stopForwardAtUtc
          '--source-server'
          sourceServer
          '--destination-server'
          destinationServer
          '--source-authfile'
          '/run/publisher/source'
          '--repository'
          'v43/studio-owner-gateway'
          '--tag'
          gatewayTag
          '--manifest-digest'
          'sha256:${gatewayDigestHex}'
          '--job-name'
          jobName
        ]
        env: [{ name: 'AZURE_CLIENT_ID', value: publisher.properties.clientId }]
        volumeMounts: [{ volumeName: 'source-auth', mountPath: '/run/publisher' }]
        resources: { cpu: json('0.5'), memory: '1Gi' }
      }]
      volumes: [{
        name: 'source-auth'
        storageType: 'Secret'
        secrets: [{ secretRef: sourceReadSecretRef, path: 'source' }]
      }]
    }
  }
}

output publisherWillBeCreated bool = createsJob
output publisherJobId string = createsJob ? job!.id : ''
