// Optional, independently approved routing of Key Vault audit events to the
// exact private operational workspace. Never link this to the main deployment.
targetScope = 'resourceGroup'

param vaultName string
param approvedVaultResourceId string
param workspaceResourceId string
param approvedAuditWorkspaceResourceId string

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}

var auditScopeAccepted = toLower(vault.id) == toLower(approvedVaultResourceId) && !empty(workspaceResourceId) && toLower(workspaceResourceId) == toLower(approvedAuditWorkspaceResourceId)

resource audit 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (auditScopeAccepted) {
  name: 'video-render-vault-audit'
  scope: vault
  properties: {
    workspaceId: workspaceResourceId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        category: 'AuditEvent'
        enabled: true
      }
    ]
  }
}

output configurationAccepted bool = auditScopeAccepted
