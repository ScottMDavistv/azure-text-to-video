// Dedicated v4.3 fixtures. No settings on the working 4.1 resources are changed.
// One approved apply only. This module grants no access and seeds no credentials.
targetScope = 'resourceGroup'
param location string = resourceGroup().location
@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
@minLength(3)
@maxLength(24)
param storageAccountName string
@minLength(3)
@maxLength(24)
param vaultName string
@minLength(5)
@maxLength(50)
param registryName string

func stripHex(text string) string => reduce(range(0, 16), text, (acc, i) => replace(acc, substring('0123456789abcdef', i, 1), ''))
var validWindow = resourceGroup().name == 'rg-textvideo-r4-window' && empty(stripHex(runId))
var scopeName = 'r4w-${runId}'
var tags = { release: 'r4-a18', a18Run: runId, windowEndUtc: windowEndUtc }

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = if (validWindow) {
  name: storageAccountName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  tags: tags
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'None', defaultAction: 'Deny' }
  }
  resource blob 'blobServices' = {
    name: 'default'
    resource container 'containers' = {
      name: scopeName
      properties: { publicAccess: 'None' }
    }
  }
  resource table 'tableServices' = {
    name: 'default'
    resource jobs 'tables' = {
      name: 'R4w${runId}'
    }
  }
  resource queue 'queueServices' = {
    name: 'default'
    resource synthetic 'queues' = {
      name: scopeName
    }
  }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = if (validWindow) {
  name: vaultName
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    enablePurgeProtection: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'None', defaultAction: 'Deny' }
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' = if (validWindow) {
  name: registryName
  location: location
  tags: tags
  sku: { name: 'Premium' }
  properties: {
    adminUserEnabled: false
    anonymousPullEnabled: false
    roleAssignmentMode: 'AbacRepositoryPermissions'
    policies: { azureADAuthenticationAsArmPolicy: { status: 'enabled' } }
    publicNetworkAccess: 'Disabled'
    networkRuleBypassOptions: 'None'
    dataEndpointEnabled: true
  }
}
output scopesPlanned bool = validWindow
