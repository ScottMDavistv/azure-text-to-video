// Release 4 A25: the synthetic Studio worker. It turns a queued synthetic job
// into a private 300 s MP4 (5 scenes x 60 s) with FFmpeg. It never renders with
// a paid provider: there is no Fal key, every paid switch is absent, and
// synthetic_worker_cli refuses unless the dedicated synthetic queue is set.
//
// Deploying it is a separately approved Azure apply into the private
// environment (A18). It runs on a one-minute schedule only while enabled (only
// during an approved test window); each execution handles at most one message
// and exits when the queue is empty. Executions can overlap; the conditional
// claim in synthetic_attempts makes each job render at most once.

@description('Deployment location')
param location string = resourceGroup().location

@description('Private Container Apps environment (A18)')
param environmentName string = 'cae-textvideo-priv'

@description('Synthetic worker identity from roles-private.bicep (queue processor, video blob, jobs table, AcrPull only)')
param identityName string = 'id-textvideo-synthetic-worker'

@description('Worker image pinned by digest: <registry>/textvideo-worker@sha256:<64 hex>')
param workerImage string

@description('Registry login server holding workerImage')
param registryServer string = 'acrtextvideo1794671698.azurecr.io'

param storageAccountName string = 'sttextvideo1794671698'
param jobsTableName string = 'VideoJobs'
param videoContainerName string = 'videos'
param syntheticQueueName string = 'textvideo-synthetic'

@description('Run on the schedule only when explicitly enabled; default off (the job exists but never starts)')
@allowed(['false', 'true'])
param enableSchedule string = 'false'

var imagePrefix = '${registryServer}/textvideo-worker@sha256:'
var imageDigest = last(split(workerImage, '@sha256:'))
var imageDigestNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(imageDigest, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var imageIsPinned = registryServer == 'acrtextvideo1794671698.azurecr.io' && workerImage == '${imagePrefix}${imageDigest}' && length(imageDigest) == 64 && empty(imageDigestNonHex)
var queueIsDedicated = syntheticQueueName != 'textvideo-jobs' && !empty(syntheticQueueName)

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: identityName
}

resource worker 'Microsoft.App/jobs@2024-03-01' = if (imageIsPinned && queueIsDedicated) {
  name: 'job-textvideo-synthetic'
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
      // Disabled: Manual (never starts by itself). Enabled: a new execution every
      // minute, one replica each (executions may overlap; claims are conditional).
      triggerType: enableSchedule == 'true' ? 'Schedule' : 'Manual'
      scheduleTriggerConfig: enableSchedule == 'true' ? {
        cronExpression: '*/1 * * * *'
        parallelism: 1
        replicaCompletionCount: 1
      } : null
      manualTriggerConfig: enableSchedule == 'true' ? null : {
        parallelism: 1
        replicaCompletionCount: 1
      }
      replicaTimeout: 1200
      replicaRetryLimit: 0
      registries: [
        {
          server: registryServer
          identity: identity.id
        }
      ]
      secrets: []
    }
    template: {
      containers: [
        {
          name: 'synthetic-worker'
          image: workerImage
          command: [
            'python'
          ]
          args: [
            'synthetic_worker_cli.py'
            '--once'
          ]
          env: [
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
            { name: 'AZURE_JOBS_TABLE', value: jobsTableName }
            { name: 'AZURE_BLOB_CONTAINER', value: videoContainerName }
            { name: 'AZURE_SYNTHETIC_JOBS_QUEUE', value: syntheticQueueName }
            { name: 'ENABLE_AUTHENTICATED_VIDEO_JOBS', value: 'true' }
            { name: 'ENABLE_PROJECT_ROUTES', value: 'true' }
            { name: 'ENABLE_SYNTHETIC_VIDEO_DISPATCH', value: 'true' }
            { name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }
            { name: 'VIDEO_PROVIDER', value: 'disabled' }
          ]
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
        }
      ]
    }
  }
}

output syntheticWorkerJobName string = (imageIsPinned && queueIsDedicated) ? worker.name : 'NOT_DEPLOYED_IMAGE_OR_QUEUE_INVALID'
