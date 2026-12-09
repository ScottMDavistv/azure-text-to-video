// Nested only: the parent verifies the exact workspace, approved scope and
// live environment routing before passing enabled=true.
targetScope = 'resourceGroup'
param enabled bool = false
param workspaceId string

resource aca 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: 'cae-textvideo-priv'
}

resource timeline 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (enabled) {
  name: 'video-render-job-timeline'
  scope: aca
  properties: {
    workspaceId: workspaceId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      { category: 'ContainerAppConsoleLogs', enabled: true }
      { category: 'ContainerAppSystemLogs', enabled: true }
    ]
  }
}
