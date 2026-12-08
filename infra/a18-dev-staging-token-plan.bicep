// Separate opt-in preview for run-named child objects of the existing Basic ACR.
// No registry settings, token credential generation, repository uploads or deletes.
targetScope = 'resourceGroup'
param previewRunChildren bool = false
param stagingRegistryName string
@minLength(12)
@maxLength(12)
param runId string

func unlisted(value string, alphabet string) string => reduce(range(0, length(alphabet)), value, (acc, i) => replace(acc, substring(alphabet, i, 1), ''))
var valid = previewRunChildren && resourceGroup().name == 'rg-textvideo-dev' && empty(unlisted(runId, '0123456789abcdef')) && length(stagingRegistryName) >= 5 && length(stagingRegistryName) <= 50 && empty(unlisted(stagingRegistryName, 'abcdefghijklmnopqrstuvwxyz0123456789'))
var scope = 'repositories/v43/${runId}'
var roles = [
  {
    suffix: 'tool-pull'
    actions: ['${scope}/publisher/content/read']
  }
  {
    suffix: 'workload-read'
    actions: ['${scope}/api/content/read', '${scope}/worker/content/read']
  }
  {
    suffix: 'stage-write'
    actions: [
      '${scope}/api/content/read'
      '${scope}/api/content/write'
      '${scope}/worker/content/read'
      '${scope}/worker/content/write'
      '${scope}/publisher/content/read'
      '${scope}/publisher/content/write'
    ]
  }
]
resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: stagingRegistryName
}
resource maps 'Microsoft.ContainerRegistry/registries/scopeMaps@2025-11-01' = [for role in roles: if (valid) {
  parent: registry
  name: 'a18-${runId}-${role.suffix}'
  properties: {
    description: 'Release 4.3 A18 staging ${runId} ${role.suffix}'
    actions: role.actions
  }
}]
resource tokens 'Microsoft.ContainerRegistry/registries/tokens@2025-11-01' = [for (role, i) in roles: if (valid) {
  parent: registry
  name: 'a18-${runId}-${role.suffix}'
  properties: {
    scopeMapId: maps[i]!.id
    status: 'disabled'
  }
}]
