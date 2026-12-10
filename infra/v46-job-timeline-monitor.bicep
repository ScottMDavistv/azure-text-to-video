// R168: an opt-in diagnostic route, not a workspace or DCR rollout.
// The operator verifies the dedicated workspace and its active ingestion
// transformations before authorizing this template. Do not export raw console.
targetScope = 'resourceGroup'

param approvedEnvironmentId string = ''
param workspaceResourceGroup string
param workspaceName string
param approvedWorkspaceId string = ''

@description('False until the exact two ingestion transforms and workspace access/retention are read back and approved.')
param ingestionTransformsVerified bool = false

resource aca 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: 'cae-textvideo-priv'
}
resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  scope: resourceGroup(workspaceResourceGroup)
  name: workspaceName
}

var accepted = ingestionTransformsVerified && resourceGroup().name == 'rg-textvideo-r4-window' && toLower(aca.id) == toLower(approvedEnvironmentId) && toLower(workspace.id) == toLower(approvedWorkspaceId)

module route './v46-job-timeline-setting.bicep' = if (accepted) {
  name: 'v46-job-timeline-diagnostic-route'
  params: {
    workspaceId: workspace.id
    enabled: aca.properties.appLogsConfiguration.destination == 'azure-monitor'
  }
}

output timelineInputsAccepted bool = accepted
