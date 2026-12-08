// Release 4.3 gateway publisher: one fresh identity and one repository-scoped write grant
// at the destination. Default off. No registry setting, public access or admin change.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param stageAccess bool = false
@minLength(5)
@maxLength(50)
param destinationRegistryName string
@minLength(12)
@maxLength(12)
param runId string
@minLength(36)
@maxLength(36)
param writerAssignmentName string

func stripHex(text string) string => reduce(range(0, 16), text, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var valid = stageAccess && resourceGroup().name == 'rg-textvideo-r4-window' && empty(stripHex(runId))
var writerRole = '2a1e307c-b015-4ebd-883e-5b7698a07328'
var gatewayRepo = 'v43/studio-owner-gateway'
var condition = '((!(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/content/read\'}) AND !(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/metadata/read\'}) AND !(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/content/write\'}) AND !(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/metadata/write\'})) OR (@Request[Microsoft.ContainerRegistry/registries/repositories:name] StringEqualsIgnoreCase \'${gatewayRepo}\'))'

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: destinationRegistryName
}

resource publisher 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (valid) {
  name: 'id-textvideo-v43-gw-publisher'
  location: location
  tags: { release: 'v4.3', purpose: 'gateway-image-publish', gatewayPublishRun: runId }
}

resource grant 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (valid) {
  name: writerAssignmentName
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', writerRole)
    principalId: publisher!.properties.principalId
    principalType: 'ServicePrincipal'
    conditionVersion: '2.0'
    condition: condition
    description: 'R4.3 gateway publish run ${runId} gatewayAcrWrite'
  }
}

output publisherIdentityId string = valid ? publisher!.id : ''
output writerAssignmentId string = valid ? grant!.id : ''
