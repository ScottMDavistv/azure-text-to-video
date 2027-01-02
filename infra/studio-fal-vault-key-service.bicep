// R206, R207: the rights of the key service, and nothing else. Independently approved preview/apply, after the service's
// identity exists. One custom role with two data actions, assigned four times, each time on one existing secret.
// No right to read a value, to list, to delete, to recover, on the vault itself, or on any other secret.
// It changes no network rule, no lock, no secret and no other assignment. Way back: delete the four assignments.
targetScope = 'resourceGroup'

param vaultName string
param approvedVaultResourceId string
@description('Object ID of the key service\'s own managed identity; used by no other program')
param keyServicePrincipalId string

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}

var accepted = !empty(keyServicePrincipalId) && toLower(vault.id) == toLower(approvedVaultResourceId)

// The same four names as backend/ledger_key_names.py; a test compares them.
resource falSecrets 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = [for name in [
  'teams-fal-happy-render'
  'team-fal-billing-read'
  'team-fal-requests-read'
  'fal-adopter-read'
]: {
  parent: vault
  name: name
}]

resource writerRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = if (accepted) {
  name: guid(resourceGroup().id, 'video-render-fal-key-service')
  properties: {
    roleName: 'Video Render Fal Key Service'
    description: 'Add a version of a secret, and change the attributes of a version. No read, list or delete.'
    type: 'CustomRole'
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: [
          'Microsoft.KeyVault/vaults/secrets/setSecret/action'
          'Microsoft.KeyVault/vaults/secrets/update/action'
        ]
        notDataActions: []
      }
    ]
    assignableScopes: [
      resourceGroup().id
    ]
  }
}

resource writeEachSecret 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in range(0, 4): if (accepted) {
  name: guid(falSecrets[i].id, keyServicePrincipalId, 'video-render-fal-key-service')
  scope: falSecrets[i]
  properties: {
    principalId: keyServicePrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: writerRole.id
  }
}]

output approvedScope bool = accepted
