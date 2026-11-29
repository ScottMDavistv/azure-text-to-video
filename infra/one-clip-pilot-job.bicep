// Release 3 one-clip pilot: one manually started job, one replica, no retries.
// Separate from worker-job.bicep, which stays inspection-only with no Fal secret.
// Deploying this file is a separately approved Azure apply. The default command is
// --check (no network); a paid run needs an explicit start-time command override
// AND both opt-in variables AND worker readiness, which stays hard-blocked here.

@description('Deployment location')
param location string = resourceGroup().location

@description('Existing Container Apps environment')
param environmentName string

@description('Dedicated pilot user-assigned identity (Key Vault secret read, pilot storage data access only)')
param pilotIdentityName string

@description('Worker image pinned by digest: <registry>/textvideo-worker@sha256:<64 hex>')
param workerImage string

@description('Registry login server holding workerImage')
param registryServer string

@description('Key Vault secret URI for the Fal key, read through the pilot identity')
param falKeySecretUri string

@description('Pilot storage account and jobs table')
param storageAccountName string
param jobsTableName string
param blobContainerName string

@description('Paid opt-ins; both default off')
@allowed(['false', 'true'])
param enableFalOneClip string = 'false'
@allowed(['false', 'true'])
param enablePaidFalWorker string = 'false'
@description('Lane-only readiness switch for the one-clip pilot; default off')
@allowed(['false', 'true'])
param enableOneClipPilotReadiness string = 'false'
@description('Explicit acknowledgement that a run may bill the Fal account; default off')
@allowed(['false', 'true'])
param acknowledgeProviderBillingRisk string = 'false'

// The image must be exactly <registryServer>/textvideo-worker@sha256:<64 lowercase hex>,
// from an ACR login server; anything else (tag, other repo or registry, short or
// non-hex digest) deploys nothing. Preflight also runs scripts/worker-image-digest.py.
var imagePrefix = '${registryServer}/textvideo-worker@sha256:'
var imageDigest = last(split(workerImage, '@sha256:'))
var imageDigestNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(imageDigest, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
// Bound to the one approved registry (same value as scripts/worker-image-digest.py LOGIN);
// supplying another ACR in both workerImage and registryServer still deploys nothing.
var approvedRegistryServer = 'acrtextvideo1794671698.azurecr.io'
var registryIsAcr = registryServer == approvedRegistryServer
var imageIsPinned = registryIsAcr && workerImage == '${imagePrefix}${imageDigest}' && length(imageDigest) == 64 && empty(imageDigestNonHex)

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: pilotIdentityName
}

resource pilot 'Microsoft.App/jobs@2024-03-01' = if (imageIsPinned) {
  name: 'job-vr-oneclip-pilot01'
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
      // Poll budget 900 s + bounded download/validation/upload + margin.
      replicaTimeout: 1800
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
      secrets: [
        {
          name: 'fal-api-key'
          keyVaultUrl: falKeySecretUri
          identity: identity.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'one-clip-pilot'
          image: workerImage
          command: [
            'python'
          ]
          args: [
            'one_clip_pilot_cli.py'
            '--check'
          ]
          env: [
            { name: 'FAL_KEY', secretRef: 'fal-api-key' }
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
            { name: 'AZURE_JOBS_TABLE', value: jobsTableName }
            { name: 'AZURE_BLOB_CONTAINER', value: blobContainerName }
            { name: 'ENABLE_FAL_ONE_CLIP', value: enableFalOneClip }
            { name: 'ENABLE_PAID_FAL_WORKER', value: enablePaidFalWorker }
            { name: 'ENABLE_ONE_CLIP_PILOT_READINESS', value: enableOneClipPilotReadiness }
            { name: 'ACKNOWLEDGE_PROVIDER_BILLING_RISK', value: acknowledgeProviderBillingRisk }
            { name: 'ENABLE_WORKER_CONSUMPTION', value: 'false' }
            { name: 'ENABLE_LIVE_VIDEO_RENDERING', value: 'false' }
          ]
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
    }
  }
}

output pilotJobName string = imageIsPinned ? pilot.name : 'NOT_DEPLOYED_IMAGE_NOT_DIGEST_PINNED'
