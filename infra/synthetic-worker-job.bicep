// Release 4 A25: the synthetic Studio worker. It turns a queued synthetic job
// into a private 300 s MP4 (5 scenes x 60 s) with FFmpeg. It never renders with
// a paid provider: there is no Fal key, every paid switch is absent, and
// synthetic_worker_cli refuses unless the dedicated synthetic queue is set.
//
// Deploying it is a separately approved Azure apply into the private
// environment (A18). It is Manual only: each owner-started execution handles at
// most one message and exits. Should two executions overlap, the conditional
// claim in synthetic_attempts makes each job render at most once.

@description('Deployment location')
param location string = resourceGroup().location

@description('Private Container Apps environment (A18); the worker never runs in the old environment')
@allowed(['cae-textvideo-priv'])
param environmentName string = 'cae-textvideo-priv'

@description('Hard end of the approved private-network window (UTC, YYYY-MM-DDTHH:MM:SSZ); tagged for the A18 teardown manifest (pre-review M-3)')
@minLength(20)
@maxLength(20)
param windowEndUtc string

@description('Worker job name: a new resource in the private environment (A18-H2)')
@allowed(['caj-textvideo-synthetic-priv'])
param workerJobName string = 'caj-textvideo-synthetic-priv'

@description('Synthetic worker identity from roles-private.bicep (queue processor, video blob, jobs table, and repository-scoped registry read)')
@allowed(['id-textvideo-synthetic-worker'])
param identityName string = 'id-textvideo-synthetic-worker'

@description('Worker image pinned by digest: <registry>/v43/<run-id>/worker@sha256:<64 hex>')
param workerImage string

@description('Registry login server holding workerImage')
param registryServer string

// Re-review R4-10: one storage target shared with backend-app.bicep and roles-private.bicep.
param storageAccountName string

// R4 A18 round 3 (A25 §5; Scott, A18 Q3): the worker writes only to the run's
// disposable scopes, never to videos or VideoJobs. The names are DERIVED from the
// A18 plan's run ID, exactly as roles-private.bicep and backend-app.bicep derive
// them, so the three templates can't disagree.
@description('A18 run ID (12 lower-case hex), the same as the network and roles deployments')
@minLength(12)
@maxLength(12)
param a18RunId string

@description('Opt in to fixed redacted R168 status lines. Does not change intake, provider or worker permissions.')
param r168JobTimelineEnabled bool = false

var r168Env = r168JobTimelineEnabled ? [{ name: 'STUDIO_JOB_TIMELINE', value: 'stderr' }] : []

var runIdNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(a18RunId, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var runIdValid = empty(runIdNonHex)
var jobsTableName = 'R4w${a18RunId}'
var videoContainerName = 'r4w-${a18RunId}'
var syntheticQueueName = 'r4w-${a18RunId}'


var imagePrefix = '${registryServer}/v43/${a18RunId}/worker@sha256:'
var imageDigest = last(split(workerImage, '@sha256:'))
var imageDigestNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(imageDigest, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var imageIsPinned = resourceGroup().name == 'rg-textvideo-r4-window' && endsWith(registryServer, '.azurecr.io') && workerImage == '${imagePrefix}${imageDigest}' && length(imageDigest) == 64 && empty(imageDigestNonHex)
var queueIsDedicated = runIdValid && syntheticQueueName != 'textvideo-jobs'

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: identityName
}

resource worker 'Microsoft.App/jobs@2024-03-01' = if (imageIsPinned && queueIsDedicated) {
  name: workerJobName
  location: location
  tags: { release: 'r4-a18', windowEndUtc: windowEndUtc, a18Run: a18RunId }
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
      // R4 (ChatGPT A25-M4): Manual only. The owner script starts one bounded
      // execution per confirmed job; nothing runs on a timer, so closing the
      // test window needs no schedule to be stopped.
      triggerType: 'Manual'
      manualTriggerConfig: {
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
          env: concat([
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
          ], r168Env)
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
        }
      ]
    }
  }
}

output storageTarget object = (imageIsPinned && queueIsDedicated) ? { account: storageAccountName, table: jobsTableName, videoContainer: videoContainerName, syntheticQueue: syntheticQueueName } : {}
output syntheticQueueName string = (imageIsPinned && queueIsDedicated) ? syntheticQueueName : ''
output triggerType string = (imageIsPinned && queueIsDedicated) ? 'Manual' : ''
output createdResourceIds array = (imageIsPinned && queueIsDedicated) ? [ worker.id ] : []
output windowEndUtc string = windowEndUtc
output a18RunId string = a18RunId
output syntheticWorkerJobName string = (imageIsPinned && queueIsDedicated) ? worker.name : 'NOT_DEPLOYED_IMAGE_OR_QUEUE_INVALID'
