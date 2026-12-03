// Release 4 A18.4 (rebuild): least-privilege data roles for the window identities.
//
// Deploy at rg-textvideo-dev (the role scopes live there). Applying this file
// is a separately approved role change. Lifecycle (verdict Q3): EVERYTHING
// here is temporary to the window.
// - The grantees are the two window-only identities in rg-textvideo-r4-window
//   (private-network.bicep). The old API identity id-textvideo-api-dev, which
//   the rollback target uses, gets nothing new.
// - Every assignment has an exact name chosen BEFORE any mutation
//   (`assignmentNames`, recorded by scripts/a18_teardown_manifest.py plan), so
//   the what-if, the post-apply check and teardown all use the same exact IDs.
// - Teardown deletes each assignment by exact ID and confirms 404 before the
//   window group (and the identities) is deleted, so no orphaned grant remains.
// - The synthetic-only queue is the one data object created inside the
//   existing storage account. It is planned by exact ID and removed at
//   teardown (empty check first); see docs/release-4-private-network.md §6.
// Every data role is scoped to ONE container, table or queue, never the
// account, resource group or vault. No identity gets any Key Vault role.

@description('Existing storage account')
@allowed(['sttextvideo1794671698'])
param storageAccountName string = 'sttextvideo1794671698'

@description('Studio journey data: private video container, jobs table, synthetic-only queue')
// R4-10: never the pilot or evidence containers.
@allowed(['videos'])
param videoContainerName string = 'videos'
@allowed(['VideoJobs'])
param jobsTableName string = 'VideoJobs'
@allowed(['textvideo-synthetic'])
param syntheticQueueName string = 'textvideo-synthetic'

@description('Existing registry')
@allowed(['acrtextvideo1794671698'])
param registryName string = 'acrtextvideo1794671698'

@description('Window resource group that holds the window identities (D44)')
@allowed(['rg-textvideo-r4-window'])
param windowResourceGroupName string = 'rg-textvideo-r4-window'

@allowed(['id-textvideo-api-win'])
param apiIdentityName string = 'id-textvideo-api-win'
@allowed(['id-textvideo-synthetic-worker'])
param workerIdentityName string = 'id-textvideo-synthetic-worker'

@description('Exact role assignment names (GUIDs) planned before the window opens: apiTable, apiQueueSend, apiBlobRead, apiAcrPull, workerQueue, workerBlob, workerTable, workerAcrPull.')
param assignmentNames object

@description('Same windowEndUtc as the network deployment; written into each assignment description.')
@minLength(20)
@maxLength(20)
param windowEndUtc string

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

// Window-temporary, empty, metadata-free. Distinct from the legacy
// textvideo-jobs queue, which gets no role.
resource syntheticQueue 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueService
  name: syntheticQueueName
}

resource apiIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: apiIdentityName
  scope: resourceGroup(windowResourceGroupName)
}

resource workerIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: workerIdentityName
  scope: resourceGroup(windowResourceGroupName)
}

// Static assignment list (who, role, scope, planned-name key).
var assignments = [
  // API: create/read jobs, send to the synthetic queue, stream private video.
  { who: 'api', role: tableDataContributor, scope: 'table', key: 'apiTable' }
  { who: 'api', role: queueMessageSender, scope: 'queue', key: 'apiQueueSend' }
  { who: 'api', role: blobDataReader, scope: 'blob', key: 'apiBlobRead' } // the API only reads and streams
  // Synthetic worker: consume the synthetic queue, write private video, update jobs.
  { who: 'worker', role: queueDataContributor, scope: 'queue', key: 'workerQueue' }
  { who: 'worker', role: blobDataContributor, scope: 'blob', key: 'workerBlob' }
  { who: 'worker', role: tableDataContributor, scope: 'table', key: 'workerTable' }
]
var blobAssignments = filter(assignments, a => a.scope == 'blob')
var tableAssignments = filter(assignments, a => a.scope == 'table')
var queueAssignments = filter(assignments, a => a.scope == 'queue')

resource blobRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in blobAssignments: {
  name: assignmentNames[item.key]
  scope: videoContainer
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 window ${windowEndUtc} ${item.key}'
  }
}]

resource tableRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in tableAssignments: {
  name: assignmentNames[item.key]
  scope: jobsTable
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 window ${windowEndUtc} ${item.key}'
  }
}]

resource queueRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in queueAssignments: {
  name: assignmentNames[item.key]
  scope: syntheticQueue
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 window ${windowEndUtc} ${item.key}'
  }
}]

resource apiPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: assignmentNames.apiAcrPull
  scope: registry
  properties: {
    principalId: apiIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A18 window ${windowEndUtc} apiAcrPull'
  }
}

resource workerPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: assignmentNames.workerAcrPull
  scope: registry
  properties: {
    principalId: workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A18 window ${windowEndUtc} workerAcrPull'
  }
}

output syntheticQueueId string = syntheticQueue.id
output blobAssignmentIds array = [for (item, i) in blobAssignments: blobRoles[i].id]
output tableAssignmentIds array = [for (item, i) in tableAssignments: tableRoles[i].id]
output queueAssignmentIds array = [for (item, i) in queueAssignments: queueRoles[i].id]
output registryAssignmentIds array = [apiPull.id, workerPull.id]
output windowEndUtc string = windowEndUtc
