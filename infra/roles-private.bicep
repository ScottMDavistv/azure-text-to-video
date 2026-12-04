// Release 4 A18.4 (rebuild round 2): disposable window data scopes and
// least-privilege grants for the window identities.
//
// Deploy at rg-textvideo-dev (the storage account and registry live there),
// AFTER private-network.bicep has created the window identities, and only
// after its own what-if is checked against their recorded principal IDs.
// Applying it is a separately approved role change.
//
// Scott, 2026-12-03 (A18 verdict Q3): the window never writes to the shared
// `videos` container or `VideoJobs` table. It gets its own run-named
// container, table and queue inside the existing account. They are absent
// before the window (preflight records the exact 404), carry the run ID in
// their names (and metadata where the service supports it), and are deleted
// by exact ID at teardown together with everything written into them.
// Lifecycle: EVERYTHING here is temporary to the window. Each grant has an
// exact name planned before any mutation, and is deleted by exact ID and
// confirmed 404 before the window identities are deleted. No identity gets
// any Key Vault role, and nothing here grants on videos, VideoJobs,
// oneclip-pilot, r3-evidence or the legacy textvideo-jobs queue.

@description('Existing storage account')
@allowed(['sttextvideo1794671698'])
param storageAccountName string = 'sttextvideo1794671698'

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

@description('Run receipt ID (12 lower-case hex), the same as the network deployment')
@minLength(12)
@maxLength(12)
param runId string

@description('Same windowEndUtc as the network deployment')
@minLength(20)
@maxLength(20)
param windowEndUtc string

@description('Exact role assignment names (GUIDs) planned before the window opens: apiTable, apiQueueSend, apiBlobRead, apiAcrPull, workerQueue, workerBlob, workerTable, workerAcrPull.')
param assignmentNames object

// Disposable, run-named data scopes (Q3).
var windowContainerName = 'r4w-${runId}'
var windowTableName = 'R4w${runId}'
var windowQueueName = 'r4w-${runId}'
var ownership = {
  release: 'r4-a18'
  a18Run: runId
  windowEndUtc: windowEndUtc
}

// Built-in role definition IDs.
var blobDataContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var blobDataReader = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
var tableDataContributor = '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
var queueMessageSender = 'c6a89b2d-59bc-44d0-9896-0f6e12d7b80a'
// The worker renews message visibility (update_message) while rendering, which
// needs messages/write; Message Processor lacks it. Scoped to the window queue.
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

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource queueService 'Microsoft.Storage/storageAccounts/queueServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource windowContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: windowContainerName
  properties: {
    publicAccess: 'None'
    metadata: ownership
  }
}

resource windowTable 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tableService
  name: windowTableName
}

resource windowQueue 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueService
  name: windowQueueName
  properties: {
    metadata: ownership
  }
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
  // API: create/read jobs, send to the window queue, stream window video.
  { who: 'api', role: tableDataContributor, scope: 'table', key: 'apiTable' }
  { who: 'api', role: queueMessageSender, scope: 'queue', key: 'apiQueueSend' }
  { who: 'api', role: blobDataReader, scope: 'blob', key: 'apiBlobRead' } // the API only reads and streams
  // Synthetic worker: consume the window queue, write window video, update jobs.
  { who: 'worker', role: queueDataContributor, scope: 'queue', key: 'workerQueue' }
  { who: 'worker', role: blobDataContributor, scope: 'blob', key: 'workerBlob' }
  { who: 'worker', role: tableDataContributor, scope: 'table', key: 'workerTable' }
]
var blobAssignments = filter(assignments, a => a.scope == 'blob')
var tableAssignments = filter(assignments, a => a.scope == 'table')
var queueAssignments = filter(assignments, a => a.scope == 'queue')

resource blobRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in blobAssignments: {
  name: assignmentNames[item.key]
  scope: windowContainer
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 run ${runId} ${item.key}'
  }
}]

resource tableRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in tableAssignments: {
  name: assignmentNames[item.key]
  scope: windowTable
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 run ${runId} ${item.key}'
  }
}]

resource queueRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for item in queueAssignments: {
  name: assignmentNames[item.key]
  scope: windowQueue
  properties: {
    principalId: item.who == 'api' ? apiIdentity.properties.principalId : workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', item.role)
    description: 'R4 A18 run ${runId} ${item.key}'
  }
}]

resource apiPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: assignmentNames.apiAcrPull
  scope: registry
  properties: {
    principalId: apiIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A18 run ${runId} apiAcrPull'
  }
}

resource workerPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: assignmentNames.workerAcrPull
  scope: registry
  properties: {
    principalId: workerIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A18 run ${runId} workerAcrPull'
  }
}

output windowContainerId string = windowContainer.id
output windowTableId string = windowTable.id
output windowQueueId string = windowQueue.id
output blobAssignmentIds array = [for (item, i) in blobAssignments: blobRoles[i].id]
output tableAssignmentIds array = [for (item, i) in tableAssignments: tableRoles[i].id]
output queueAssignmentIds array = [for (item, i) in queueAssignments: queueRoles[i].id]
output registryAssignmentIds array = [apiPull.id, workerPull.id]
output runId string = runId
output windowEndUtc string = windowEndUtc
