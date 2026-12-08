// Release 4.3 gateway publish: run-named staging scope maps and tokens in the existing dev ACR.
// Created DISABLED. Enabling a token and generating its password are separate, approved operator
// steps; no credential is generated, stored or output here. No registry setting changes.
targetScope = 'resourceGroup'
param previewRunChildren bool = false
param stagingRegistryName string
@minLength(12)
@maxLength(12)
param runId string

func unlisted(value string, alphabet string) string => reduce(range(0, length(alphabet)), value, (acc, i) => replace(acc, substring(alphabet, i, 1), ''))
var valid = previewRunChildren && resourceGroup().name == 'rg-textvideo-dev' && empty(unlisted(runId, '0123456789abcdef')) && length(stagingRegistryName) >= 5 && length(stagingRegistryName) <= 50 && empty(unlisted(stagingRegistryName, 'abcdefghijklmnopqrstuvwxyz0123456789'))
var gateway = 'repositories/v43/studio-owner-gateway'
var helper = 'repositories/v43/gateway-publisher'
var roles = [
  {
    suffix: 'upload'
    actions: ['${gateway}/content/read', '${gateway}/content/write']
  }
  {
    suffix: 'read'
    actions: ['${gateway}/content/read']
  }
  {
    suffix: 'tool-upload'
    actions: ['${helper}/content/read', '${helper}/content/write']
  }
  {
    suffix: 'tool-pull'
    actions: ['${helper}/content/read']
  }
]
resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: stagingRegistryName
}
resource maps 'Microsoft.ContainerRegistry/registries/scopeMaps@2025-11-01' = [for role in roles: if (valid) {
  parent: registry
  name: 'v43gw-${runId}-${role.suffix}'
  properties: {
    description: 'Release 4.3 gateway publish ${runId} ${role.suffix}'
    actions: role.actions
  }
}]
resource tokens 'Microsoft.ContainerRegistry/registries/tokens@2025-11-01' = [for (role, i) in roles: if (valid) {
  parent: registry
  name: 'v43gw-${runId}-${role.suffix}'
  properties: {
    scopeMapId: maps[i]!.id
    status: 'disabled'
  }
}]
