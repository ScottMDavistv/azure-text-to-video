// Billing observation only. Refer to the release runbook for the external, narrowly
// scoped grants. This template creates no secrets, storage, role grants or render jobs.
targetScope = 'resourceGroup'

@allowed(['dev', 'production'])
param environment string
param expectedResourceGroupId string
param expectedTenantId string
param caeName string
param location string = resourceGroup().location
param registryName string
@minLength(64)
@maxLength(64)
param imageDigest string
param storageAccountName string
param falAccount string
param falVaultName string
@minLength(32)
@maxLength(32)
param falSecretVersion string
param falIdentityResourceName string
param azureIdentityResourceName string

@description('Defaults to manual configuration checks only. Enable with a separately approved rollout.')
param collectFal bool = false
param collectAzure bool = false

func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
var correctResourceGroup = toLower(resourceGroup().id) == toLower(expectedResourceGroupId)
var correctTenant = tenant().tenantId == expectedTenantId && subscription().tenantId == expectedTenantId
var separateIdentities = toLower(falIdentityResourceName) != toLower(azureIdentityResourceName)
var pinsValid = empty(nonHex(imageDigest)) && empty(nonHex(falSecretVersion))
var inPlan = correctResourceGroup && correctTenant && separateIdentities && pinsValid

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: caeName
}
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}
resource falIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: falIdentityResourceName
}
resource azureIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: azureIdentityResourceName
}

var lanes = [
  { source: 'fal', enabled: collectFal, cron: '*/15 * * * *' }
  { source: 'azure', enabled: collectAzure, cron: '19 1 * * *' }
]

resource collectors 'Microsoft.App/jobs@2024-03-01' = [for lane in lanes: if (inPlan) {
  name: 'job-s51-${environment}-bill-${lane.source}'
  location: location
  tags: { workload: 'studio-billing', environment: environment }
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${lane.source == 'fal' ? falIdentity.id : azureIdentity.id}': {} } }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: lane.enabled ? 'Schedule' : 'Manual'
      manualTriggerConfig: lane.enabled ? null : { parallelism: 1, replicaCompletionCount: 1 }
      scheduleTriggerConfig: lane.enabled ? { cronExpression: lane.cron, parallelism: 1, replicaCompletionCount: 1 } : null
      replicaRetryLimit: 0
      replicaTimeout: 90
      registries: [{ server: registry.properties.loginServer, identity: lane.source == 'fal' ? falIdentity.id : azureIdentity.id }]
      secrets: []
    }
    template: {
      containers: [{
        name: 'billing-collector'
        image: '${registry.properties.loginServer}/v51/billing@sha256:${imageDigest}'
        command: ['python']
        args: ['-m', 'studio_billing_collect', lane.enabled ? '--run' : '--check', lane.source]
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: concat([
          { name: 'ENABLE_STUDIO_BILLING_COLLECTOR', value: 'true' }
          { name: 'AZURE_CLIENT_ID', value: lane.source == 'fal' ? falIdentity.properties.clientId : azureIdentity.properties.clientId }
          { name: 'STUDIO_BILLING_ENV', value: environment }
          { name: 'STUDIO_BILLING_STORAGE_ACCOUNT', value: storageAccountName }
        ], lane.source == 'fal' ? [
          { name: 'STUDIO_BILLING_FAL_ACCOUNT', value: falAccount }
          { name: 'STUDIO_BILLING_FAL_VAULT', value: falVaultName }
          { name: 'STUDIO_BILLING_FAL_SECRET_VERSION', value: falSecretVersion }
        ] : [
          { name: 'STUDIO_BILLING_AZURE_SUBSCRIPTION', value: subscription().subscriptionId }
        ])
      }]
    }
  }
}]

output scopeAndPinsMatched bool = inPlan
