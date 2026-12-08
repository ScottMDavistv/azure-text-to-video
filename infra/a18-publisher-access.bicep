// Write access for the publisher, only in the separately approved A18 scope.
// No credentials, workload run, storage access, or baseline scope in this module.
targetScope = 'resourceGroup'

@minLength(5)
@maxLength(50)
param registryName string

@minLength(12)
@maxLength(12)
param runId string

@minLength(36)
@maxLength(36)
param publisherAssignmentName string

param location string = resourceGroup().location

func stripHex(text string) string => reduce(range(0, 16), text, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var isWindow = resourceGroup().name == 'rg-textvideo-r4-window' && empty(stripHex(runId))
var writerRole = '2a1e307c-b015-4ebd-883e-5b7698a07328'
var apiRepo = 'v43/${runId}/api'
var workerRepo = 'v43/${runId}/worker'
var condition = '((!(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/content/read\'}) AND !(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/metadata/read\'}) AND !(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/content/write\'}) AND !(ActionMatches{\'Microsoft.ContainerRegistry/registries/repositories/metadata/write\'})) OR (@Request[Microsoft.ContainerRegistry/registries/repositories:name] StringEqualsIgnoreCase \'${apiRepo}\' OR @Request[Microsoft.ContainerRegistry/registries/repositories:name] StringEqualsIgnoreCase \'${workerRepo}\'))'

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}

resource publisher 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (isWindow) {
  name: 'id-textvideo-a18-publisher'
  location: location
  tags: { release: 'r4-a18', a18Run: runId }
}

resource grant 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (isWindow) {
  name: publisherAssignmentName
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', writerRole)
    principalId: publisher!.properties.principalId
    principalType: 'ServicePrincipal'
    conditionVersion: '2.0'
    condition: condition
    description: 'R4 A18 run ${runId} publisherAcrWrite'
  }
}

output publisherIdentityId string = isWindow ? publisher!.id : ''
output publisherAssignmentId string = isWindow ? grant!.id : ''
