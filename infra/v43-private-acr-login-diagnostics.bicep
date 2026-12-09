// Standalone and off by default. Do not link to a routine deployment.
// One ARM child deployment record may be written in addition to the one
// diagnostic setting. Before apply, require the setting absent or identical.
targetScope = 'resourceGroup'

param enableLoginDiagnostics bool = false
param privateRegistryName string
param approvedRegistryResourceId string
param privateWorkspaceResourceGroup string
param privateWorkspaceName string
param approvedWorkspaceResourceId string

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: privateRegistryName
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  scope: resourceGroup(privateWorkspaceResourceGroup)
  name: privateWorkspaceName
}

var targetMatches = toLower(registry.id) == toLower(approvedRegistryResourceId) && toLower(workspace.id) == toLower(approvedWorkspaceResourceId)
var checkRequested = enableLoginDiagnostics && targetMatches

// The parent resource condition can only use deployment-start values.
// Read actual policy in the parent and pass its result to a nested deployment;
// it will be a start-time parameter there. Keep reference() calls out of
// the disabled / wrong-target path with ARM's lazy ternary.
module setting 'v43-private-acr-login-setting.bicep' = if (checkRequested) {
  name: 'v43-acr-login-${uniqueString(deployment().name, registry.id, workspace.id)}'
  params: {
    registryName: privateRegistryName
    approvedRegistryResourceId: approvedRegistryResourceId
    workspaceResourceGroup: privateWorkspaceResourceGroup
    workspaceName: privateWorkspaceName
    approvedWorkspaceResourceId: approvedWorkspaceResourceId
    securityReadbackPassed: (checkRequested
      ? registry.properties.publicNetworkAccess == 'Disabled' && registry.properties.adminUserEnabled == false && workspace.properties.publicNetworkAccessForQuery == 'Disabled'
      : false)
  }
}

output configurationAccepted bool = checkRequested ? setting!.outputs.configurationAccepted : false
