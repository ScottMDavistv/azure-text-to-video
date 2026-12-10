// Nested only: deploy v43-private-acr-login-diagnostics.bicep, never this file.
// The parent computes securityReadbackPassed from actual existing properties.
targetScope = 'resourceGroup'

param registryName string
param approvedRegistryResourceId string
param workspaceResourceGroup string
param workspaceName string
param approvedWorkspaceResourceId string
param securityReadbackPassed bool = false

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  scope: resourceGroup(workspaceResourceGroup)
  name: workspaceName
}

var configurationAccepted = securityReadbackPassed && toLower(registry.id) == toLower(approvedRegistryResourceId) && toLower(workspace.id) == toLower(approvedWorkspaceResourceId)

resource diagnostic 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (configurationAccepted) {
  name: 'video-render-private-acr-login'
  scope: registry
  properties: {
    workspaceId: workspace.id
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        category: 'ContainerRegistryLoginEvents'
        enabled: true
      }
    ]
  }
}

output configurationAccepted bool = configurationAccepted
