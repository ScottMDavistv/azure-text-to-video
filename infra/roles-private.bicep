// Release 4 A18.4: least-privilege data roles for the Studio/API/worker path.
// Every assignment is scoped to ONE container, table or queue, never the
// storage account, resource group or whole vault. Applying this file is a
// separately approved role change. Removing the older, broader assignments
// (for example the API identity's vault-wide Key Vault Secrets User) is a
// separate owner step, recorded in docs/release-4-private-network.md.

@description('Existing storage account')
@allowed(['sttextvideo1794671698'])
param storageAccountName string = 'sttextvideo1794671698'

@description('Studio journey data: private video container, jobs table, synthetic-only queue')
// Re-review R4-10: never the pilot container; the API role stays on `videos`.
@allowed(['videos'])
param videoContainerName string = 'videos'
@allowed(['VideoJobs'])
param jobsTableName string = 'VideoJobs'
@allowed(['textvideo-synthetic'])
param syntheticQueueName string = 'textvideo-synthetic'

@description('Existing API identity (Studio routes)')
@allowed(['id-textvideo-api-dev'])
param apiIdentityName string = 'id-textvideo-api-dev'

@description('Synthetic worker identity (created here; no Key Vault or provider access)')
@allowed(['id-textvideo-synthetic-worker'])
param syntheticWorkerIdentityName string = 'id-textvideo-synthetic-worker'

param location string = resourceGroup().location

@description('Existing registry; the synthetic worker identity may only pull from it')
@allowed(['acrtextvideo1794671698'])
param registryName string = 'acrtextvideo1794671698'

// Built-in role definition IDs.
var blobDataContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var blobDataReader = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
var tableDataContributor = '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
var queueMessageSender = 'c6a89b2d-59bc-44d0-9896-0f6e12d7b80a'
// The worker renews message visibility (update_message) while rendering, which
// needs messages/write; Message Processor lacks it. Scoped to the one queue.
var queueDataContributor = '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
var acrPull = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource videoContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: blobService
  name: videoContainerName
}

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource jobsTable 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' existing = {
  parent: tableService
  name: jobsTableName
}

resource queueService 'Microsoft.Storage/storageAccounts/queueServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

// The synthetic-only queue is created here (empty, metadata-free) so its role
// can be scoped to it. It is distinct from the legacy textvideo-jobs queue.
resource syntheticQueue 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueService
  name: syntheticQueueName
}

resource apiIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: apiIdentityName
}

resource workerIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: syntheticWorkerIdentityName
  location: location
  tags: {
    project: 'azure-text-to-video'
    environment: 'development'
    release: 'r4-a18'
  }
}

// Static assignment list (who, role, scope). Principal IDs are resolved per
// assignment below, so the loop shape is known before deployment.
var assignments = [
  // API: create/read jobs, send to the synthetic queue, stream private video.
  { who: 'api', role: tableDataContributor, scope: 'table', label: 'api-table' }
  { who: 'api', role: queueMessageSender, scope: 'queue', label: 'api-queue-send' }
  { who: 'api', role: blobDataReader, scope: 'blob', label: 'api-blob-read' } // the API only reads and streams
  // Synthetic worker: consume the synthetic queue, write private video, update jobs.
  { who: 'worker', role: queueDataContributor, scope: 'queue', label: 'worker-queue' }
  { who: 'worker', role: blobDataContributor, scope: 'blob', label: 'worker-blob' }
  { who: 'worker', role: tableDataContributor, scope: 'table', label: 'worker-table' }
]
var blobAssignments = filter(assignments, a => a.scope == 'blob')
var tableAssignments = filter(assignments, a => a.scope == 'table')
var queueAssignments = filter(assignments, a => a.scope == 'queue')

resource blobRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in blobAssignments: {
  name: guid(videoContainer.id, item.who, item.role)
  scope: videoContainer
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 ${item.label}'
  }
}]

resource tableRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in tableAssignments: {
  name: guid(jobsTable.id, item.who, item.role)
  scope: jobsTable
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 ${item.label}'
  }
}]

resource queueRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in queueAssignments: {
  name: guid(syntheticQueue.id, item.who, item.role)
  scope: syntheticQueue
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 ${item.label}'
  }
}]

resource workerPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, 'worker', acrPull)
  scope: registry
  properties: {
    principalId: workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A18 worker-acr-pull'
  }
}

// Verdict M4: the API in the new environment pulls its image with its own
// identity (backend-app.bicep registries[].identity). Grant that explicitly at
// registry scope instead of relying on an inherited assignment; A18.4 still
// inventories effective (inherited, group and custom) roles.
resource apiPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, 'api', acrPull)
  scope: registry
  properties: {
    principalId: apiIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A18 api-acr-pull'
  }
}

output syntheticWorkerIdentityId string = workerIdentity.id
output syntheticQueueName string = syntheticQueue.name
