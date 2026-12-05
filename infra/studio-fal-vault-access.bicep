// Independently approved preview/apply after the exact vault and secret names
// exist. No role is assigned at vault, resource-group, or subscription scope.
targetScope = 'resourceGroup'

param vaultName string
param approvedVaultResourceId string
param renderPrincipalId string
param settlementPrincipalId string

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}

var configurationAccepted = !empty(renderPrincipalId) && !empty(settlementPrincipalId) && toLower(renderPrincipalId) != toLower(settlementPrincipalId) && toLower(vault.id) == toLower(approvedVaultResourceId)

resource falSecrets 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = [for name in [
  'fal-render'
  'fal-billing-read'
  'fal-requests-read'
]: {
  parent: vault
  name: name
}]

var secretsUserRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
var assignments = [
  renderPrincipalId
  settlementPrincipalId
  settlementPrincipalId
]

resource readEachSecret 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (principal, i) in assignments: if (configurationAccepted) {
  name: guid(falSecrets[i].id, principal, secretsUserRole)
  scope: falSecrets[i]
  properties: {
    principalId: principal
    principalType: 'ServicePrincipal'
    roleDefinitionId: secretsUserRole
  }
}]

output approvedScopeAndDistinctPrincipals bool = configurationAccepted
