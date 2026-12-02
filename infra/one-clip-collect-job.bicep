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

@description('Optional Key Vault secret URI holding the recorded fal.media file URL (D6-a). Empty = no URL.')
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

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: pilotIdentityName
}

resource collect 'Microsoft.App/jobs@2024-03-01' = if (imageIsPinned) {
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

output collectJobName string = imageIsPinned ? collect.name : 'NOT_DEPLOYED_IMAGE_NOT_DIGEST_PINNED'
