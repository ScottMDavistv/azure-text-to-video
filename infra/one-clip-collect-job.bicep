// Release 4 A20.2: collect-only recovery of the Release 3 pilot clip.
// One manually started job, one replica, no retries. It has NO Fal key and NO paid
// switches: it cannot send a Fal request. Deploying it is a separately approved
// Azure apply, and starting it is a separately approved live run. The default
// command is --check (no network). The collect run is a start-time command
// override: one_clip_collect_cli.py --collect-only --source fal-cdn.

@description('Deployment location')
param location string = resourceGroup().location

@description('Existing Container Apps environment')
param environmentName string

@description('The existing R3 pilot identity (pilot blob container + VideoJobs table roles only)')
param pilotIdentityName string

@description('Worker image pinned by digest: <registry>/textvideo-worker@sha256:<64 hex>')
param workerImage string

@description('Registry login server holding workerImage')
param registryServer string

@description('Optional Key Vault secret URI for the recorded fal.media file URL (D6-a). Empty = no URL. Must name the dedicated secret one-clip-collect-media-url; any other secret (for example the Fal key) deploys nothing.')
param mediaUrlSecretUri string = ''

@description('Pilot storage account, jobs table and private blob container')
param storageAccountName string
param jobsTableName string
param blobContainerName string

@description('Collect opt-in; default off')
@allowed(['false', 'true'])
param enableOneClipCollect string = 'false'

var imagePrefix = '${registryServer}/textvideo-worker@sha256:'
var imageDigest = last(split(workerImage, '@sha256:'))
var imageDigestNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(imageDigest, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var approvedRegistryServer = 'acrtextvideo1794671698.azurecr.io'
var registryIsAcr = registryServer == approvedRegistryServer
var imageIsPinned = registryIsAcr && workerImage == '${imagePrefix}${imageDigest}' && length(imageDigest) == 64 && empty(imageDigestNonHex)
var hasMediaUrl = !empty(mediaUrlSecretUri)
// Only the dedicated secret may be mounted: https://<vault>.vault.azure.net/secrets/one-clip-collect-media-url[/<version>]
// Padded split so every index exists; ARM evaluates all operands of && eagerly.
var mediaUrlParts = split('${mediaUrlSecretUri}//////', '/')
var mediaUrlOk = !hasMediaUrl || (startsWith(mediaUrlSecretUri, 'https://') && mediaUrlParts[3] == 'secrets' && mediaUrlParts[4] == 'one-clip-collect-media-url' && length(split(mediaUrlSecretUri, '/')) <= 6)

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: pilotIdentityName
}

// Before any collect run, the R3 pilot identity's Key Vault role for the Fal key
// must be removed (A7.3 cleanup, separately approved), so this job's identity
// cannot read the render key at all.
resource collect 'Microsoft.App/jobs@2024-03-01' = if (imageIsPinned && mediaUrlOk) {
  name: 'job-vr-oneclip-collect01'
  location: location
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
      secrets: hasMediaUrl ? [
        {
          name: 'collect-media-url'
          keyVaultUrl: mediaUrlSecretUri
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
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
            { name: 'AZURE_JOBS_TABLE', value: jobsTableName }
            { name: 'AZURE_BLOB_CONTAINER', value: blobContainerName }
            { name: 'ENABLE_ONE_CLIP_COLLECT', value: enableOneClipCollect }
          ], hasMediaUrl ? [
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

output collectJobName string = !imageIsPinned ? 'NOT_DEPLOYED_IMAGE_NOT_DIGEST_PINNED' : (!mediaUrlOk ? 'NOT_DEPLOYED_SECRET_NOT_DEDICATED' : collect.name)
