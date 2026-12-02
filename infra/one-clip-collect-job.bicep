// Release 4 A20.2: collect-only recovery of the Release 3 pilot clip.
// One manually started job, one replica, no retries. It has NO Fal key, NO paid
// switches, and its OWN identity (created here) that can reach only:
//   - blob container oneclip-pilot (write the one clip, read it back),
//   - table VideoJobs (job, intent, reservation, project/membership rows),
//   - the single Key Vault secret one-clip-collect-media-url (only if used),
//   - AcrPull on the one registry.
// It has no role on the Fal render-key secret, so it cannot read that key.
// Deploying it (and its roles) is a separately approved Azure apply + role
// change; starting it is a separately approved live run whose exact start body
// is bound by the owner script. The default command is --check (no network).
//
// Everything that decides where it runs and what it can touch is fixed here,
// not a caller choice (ChatGPT A20.2-H1). The image digest must be written into
// reviewedImageDigest by a reviewed commit; until then nothing deploys.

@description('Deployment location')
param location string = resourceGroup().location

@description('Mount the dedicated media-URL secret (D6 fal-cdn source). false = owner-collected source only.')
param useMediaUrlSecret bool = false

@description('Collect opt-in; default off')
@allowed(['false', 'true'])
param enableOneClipCollect string = 'false'

// Fixed targets (the R3 pilot estate; collect runs before the A18 cutover).
var environmentName = 'cae-textvideo-dev'
var storageAccountName = 'sttextvideo1794671698'
var jobsTableName = 'VideoJobs'
var blobContainerName = 'oneclip-pilot'
var vaultName = 'kv-textvideo-1794671698'
var mediaUrlSecretName = 'one-clip-collect-media-url'
var registryServer = 'acrtextvideo1794671698.azurecr.io'
var registryName = 'acrtextvideo1794671698'
// Set by a reviewed commit to the digest of the built, smoke-tested worker image.
var reviewedImageDigest = 'UNREVIEWED'
var digestIsHex = length(reviewedImageDigest) == 64 && empty(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(reviewedImageDigest, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', ''))
var workerImage = '${registryServer}/textvideo-worker@sha256:${reviewedImageDigest}'

var blobDataContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var tableDataContributor = '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
var keyVaultSecretsUser = '4633458b-17de-408a-b874-0445c86b69e6'
var acrPull = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource pilotContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: blobService
  name: blobContainerName
}

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource jobsTable 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' existing = {
  parent: tableService
  name: jobsTableName
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}

resource mediaUrlSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: mediaUrlSecretName
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (digestIsHex) {
  name: 'id-textvideo-oneclip-collect'
  location: location
  tags: {
    project: 'azure-text-to-video'
    environment: 'development'
    release: 'r4-a20'
  }
}

resource blobRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (digestIsHex) {
  name: guid(pilotContainer.id, 'oneclip-collect', blobDataContributor)
  scope: pilotContainer
  properties: {
    principalId: identity!.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobDataContributor)
    description: 'R4 A20.2 collect: oneclip-pilot only'
  }
}

resource tableRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (digestIsHex) {
  name: guid(jobsTable.id, 'oneclip-collect', tableDataContributor)
  scope: jobsTable
  properties: {
    principalId: identity!.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', tableDataContributor)
    description: 'R4 A20.2 collect: VideoJobs only'
  }
}

resource secretRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (digestIsHex && useMediaUrlSecret) {
  name: guid(mediaUrlSecret.id, 'oneclip-collect', keyVaultSecretsUser)
  scope: mediaUrlSecret
  properties: {
    principalId: identity!.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUser)
    description: 'R4 A20.2 collect: the one media-URL secret only'
  }
}

resource pullRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (digestIsHex) {
  name: guid(registry.id, 'oneclip-collect', acrPull)
  scope: registry
  properties: {
    principalId: identity!.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    description: 'R4 A20.2 collect: pull'
  }
}

resource collect 'Microsoft.App/jobs@2024-03-01' = if (digestIsHex) {
  name: 'job-vr-oneclip-collect01'
  location: location
  dependsOn: [
    blobRole
    tableRole
    pullRole
  ]
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 600
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registryServer
          identity: identity.id
        }
      ]
      secrets: useMediaUrlSecret ? [
        {
          name: 'collect-media-url'
          keyVaultUrl: '${vault.properties.vaultUri}secrets/${mediaUrlSecretName}'
          identity: identity.id
        }
      ] : []
    }
    template: {
      containers: [
        {
          name: 'one-clip-collect'
          image: workerImage
          command: [
            'python'
          ]
          args: [
            'one_clip_collect_cli.py'
            '--check'
          ]
          env: concat([
            { name: 'AZURE_CLIENT_ID', value: identity!.properties.clientId }
            { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
            { name: 'AZURE_JOBS_TABLE', value: jobsTableName }
            { name: 'AZURE_BLOB_CONTAINER', value: blobContainerName }
            { name: 'ENABLE_ONE_CLIP_COLLECT', value: enableOneClipCollect }
          ], useMediaUrlSecret ? [
            { name: 'ONE_CLIP_COLLECT_MEDIA_URL', secretRef: 'collect-media-url' }
          ] : [])
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
    }
  }
}

output collectJobName string = digestIsHex ? collect.name : 'NOT_DEPLOYED_IMAGE_DIGEST_NOT_REVIEWED'
