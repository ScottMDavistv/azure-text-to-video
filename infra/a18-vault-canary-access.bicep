// The dedicated probe can read only the disposable canary, never a Fal secret.
// Create and verify the canary's pinned version under its own approval first.
targetScope = 'resourceGroup'
param location string = resourceGroup().location
param vaultName string
@minLength(12)
@maxLength(12)
param runId string
@minLength(36)
@maxLength(36)
param assignmentName string

func stripHex(text string) string => reduce(range(0, 16), text, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var isWindow = resourceGroup().name == 'rg-textvideo-r4-window' && length(runId) == 12 && empty(stripHex(runId))
var secretName = 'a18-proof-${runId}'
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = { name: vaultName }
resource canary 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: secretName
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (isWindow) {
  name: 'id-textvideo-a18-vault-probe'
  location: location
  tags: { release: 'r4-a18', a18Run: runId }
}
resource assignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (isWindow) {
  name: assignmentName
  scope: canary
  properties: {
    principalId: identity!.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
    description: 'v4.3 A18 test credential read ${runId}'
  }
}
output secretId string = isWindow ? canary.id : ''
output assignmentId string = isWindow ? assignment.id : ''
