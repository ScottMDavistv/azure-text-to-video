// Release 4.2.2. Standalone preview/apply in a dedicated retention resource group.
// Not called by main.bicep. No secret values, identities or access grants.
targetScope = 'resourceGroup'

@minLength(3)
@maxLength(24)
param vaultName string
param location string = resourceGroup().location

@description('Exact, separately approved resource group that persists beyond dev teardown')
param approvedRetentionResourceGroupId string

@description('Exact resource group used for routine Video Render development teardown')
param routineDevResourceGroupId string

var targetOk = !empty(routineDevResourceGroupId) && toLower(resourceGroup().id) == toLower(approvedRetentionResourceGroupId) && toLower(resourceGroup().id) != toLower(routineDevResourceGroupId)

resource credentialVault 'Microsoft.KeyVault/vaults@2023-07-01' = if (targetOk) {
  name: vaultName
  location: location
  tags: {
    project: 'azure-text-to-video'
    retention: 'keep-outside-development-teardown'
  }
  properties: {
    tenantId: subscription().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    accessPolicies: []
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 90
    enablePurgeProtection: true
    enabledForDeployment: false
    enabledForDiskEncryption: false
    enabledForTemplateDeployment: false
    publicNetworkAccess: 'Disabled'
    networkAcls: {
      bypass: 'None'
      defaultAction: 'Deny'
    }
  }
}

output configurationAccepted bool = targetOk
