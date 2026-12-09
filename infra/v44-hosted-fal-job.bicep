// One new manual hosted Fal job per role. No identity, vault, role grant, or secret value is created.
// Review both jobs' exact pins and permissions separately before any start.
targetScope = 'resourceGroup'

@allowed(['render', 'settlement'])
param role string
param location string = 'eastus'
@minLength(12)
@maxLength(12)
param releaseRunId string
@minLength(12)
@maxLength(12)
param storageRunId string
@allowed(['acrv437adb5497afca.azurecr.io'])
param registryServer string
param workerImage string
param storageAccountName string
param renderIdentityName string
param settlementIdentityName string
param vaultName string
param renderSecretVersion string = ''
param billingSecretVersion string = ''
param requestsSecretVersion string = ''
param hostedOwnerId string = ''
param hostedProjectId string = ''
param hostedJobId string = ''
param hostedPromptSha256 string = ''
param approvedCents int = 0
param approvedDurationSeconds int = 5
param notAfterUtc string = ''
param runEnabled bool = false

@description('Opt-in R165 status events for the pinned render job. Does not enable paid execution.')
param r165WorkerStatusEnabled bool = false

@description('Opt in to fixed redacted R168 status lines. Does not change intake, provider or worker permissions.')
param r168JobTimelineEnabled bool = false

var r168Env = r168JobTimelineEnabled ? [{ name: 'STUDIO_JOB_TIMELINE', value: 'stderr' }] : []

func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
func validPin(v string, count int) bool => length(v) == count && empty(nonHex(v))
func canonicalUuid(v string) bool => length(v) == 36 && v != '00000000-0000-0000-0000-000000000000' && empty(nonHex(replace(v, '-', ''))) && substring(v, 8, 1) == '-' && substring(v, 13, 1) == '-' && substring(v, 18, 1) == '-' && substring(v, 23, 1) == '-' && length(split(v, '-')) == 5

var parts = split(workerImage, '@sha256:')
var pinnedImage = length(parts) == 2 && first(parts) == '${registryServer}/v43/${storageRunId}/worker' && validPin(last(parts), 64)
var scoped = resourceGroup().name == 'rg-textvideo-r4-window' && location == 'eastus' && validPin(releaseRunId, 12) && validPin(storageRunId, 12)
var identityNamesOk = !empty(renderIdentityName) && !empty(settlementIdentityName) && toLower(renderIdentityName) != toLower(settlementIdentityName)
var bindOk = canonicalUuid(hostedOwnerId) && canonicalUuid(hostedProjectId) && canonicalUuid(hostedJobId)
var cutoffOk = length(notAfterUtc) == 20 && endsWith(notAfterUtc, 'Z')
var consentOk = bindOk && validPin(hostedPromptSha256, 64) && contains([5, 10, 15], approvedDurationSeconds) && approvedCents == 10 * approvedDurationSeconds && cutoffOk
var secretVersionsOk = !empty(vaultName) && (role == 'render' ? validPin(renderSecretVersion, 32) : (validPin(billingSecretVersion, 32) && validPin(requestsSecretVersion, 32)))
// Status evidence can only be collected for one named render job, even in check mode.
var r165StatusScopeOk = !r165WorkerStatusEnabled || (role == 'render' && canonicalUuid(hostedJobId))
var inPlan = pinnedImage && scoped && identityNamesOk && r165StatusScopeOk && (!runEnabled || (consentOk && secretVersionsOk))
var renderRun = runEnabled && role == 'render'
var settleRun = runEnabled && role == 'settlement'
var name = 'job-v44-fal-${role}-${releaseRunId}'
var tableName = 'R4w${storageRunId}'
var containerName = 'r4w-${storageRunId}'

resource render 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: renderIdentityName
}
resource settlement 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: settlementIdentityName
}
resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: 'cae-textvideo-priv'
}
var roleId = role == 'render' ? render.id : settlement.id
var roleClientId = role == 'render' ? render.properties.clientId : settlement.properties.clientId
var renderArgs = [
  'one_clip_pilot_cli.py'
  '--run'
  '--enable-paid-run'
  '--job-id'
  hostedJobId
  '--project-id'
  hostedProjectId
  '--owner-id'
  hostedOwnerId
]
var noSpendArgs = r165WorkerStatusEnabled ? ['one_clip_pilot_cli.py', '--check', '--job-id', hostedJobId] : ['worker_runtime.py', '--check']
var r165Env = r165WorkerStatusEnabled ? [{ name: 'STUDIO_WORKER_STATUS_EVENTS', value: 'stderr' }] : []
var settlementArgs = [
  'studio_settlement_worker.py'
  '--run-once'
  '--job-id'
  hostedJobId
  '--project-id'
  hostedProjectId
  '--owner-id'
  hostedOwnerId
  '--not-after'
  notAfterUtc
]
var envCommon = [
  { name: 'AZURE_CLIENT_ID', value: roleClientId }
  { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
  { name: 'AZURE_JOBS_TABLE', value: tableName }
  { name: 'AZURE_BLOB_CONTAINER', value: containerName }
  { name: 'STUDIO_ONE_CLIP_STORAGE_ACCOUNT', value: storageAccountName }
  { name: 'STUDIO_ONE_CLIP_TABLE', value: tableName }
  { name: 'STUDIO_ONE_CLIP_CONTAINER', value: containerName }
  { name: 'STUDIO_HOSTED_FAL_WORKER', value: renderRun ? 'true' : 'false' }
  { name: 'STUDIO_HOSTED_FAL_SETTLEMENT', value: settleRun ? 'true' : 'false' }
  { name: 'STUDIO_HOSTED_FAL_OWNER_ID', value: hostedOwnerId }
  { name: 'STUDIO_HOSTED_FAL_PROJECT_ID', value: hostedProjectId }
  { name: 'STUDIO_HOSTED_FAL_JOB_ID', value: hostedJobId }
  { name: 'STUDIO_HOSTED_FAL_PROMPT_SHA256', value: hostedPromptSha256 }
  { name: 'STUDIO_HOSTED_FAL_APPROVED_CENTS', value: string(approvedCents) }
  { name: 'STUDIO_HOSTED_FAL_APPROVED_DURATION_SECONDS', value: string(approvedDurationSeconds) }
  { name: 'STUDIO_HOSTED_FAL_NOT_AFTER', value: notAfterUtc }
  { name: 'STUDIO_FAL_VAULT_NAME', value: vaultName }
  { name: 'STUDIO_FAL_RENDER_CLIENT_ID', value: render.properties.clientId }
  { name: 'STUDIO_FAL_SETTLEMENT_CLIENT_ID', value: settlement.properties.clientId }
  { name: 'ENABLE_FAL_ONE_CLIP', value: renderRun ? 'true' : 'false' }
  { name: 'ENABLE_PAID_FAL_WORKER', value: renderRun ? 'true' : 'false' }
  { name: 'ENABLE_ONE_CLIP_PILOT_READINESS', value: renderRun ? 'true' : 'false' }
  { name: 'ACKNOWLEDGE_PROVIDER_BILLING_RISK', value: renderRun ? 'true' : 'false' }
  { name: 'ENABLE_STUDIO_VAULT_RENDER', value: renderRun ? 'true' : 'false' }
  { name: 'ENABLE_ONE_CLIP_SETTLEMENT', value: settleRun ? 'true' : 'false' }
  { name: 'ENABLE_STUDIO_AUTO_SETTLEMENT', value: settleRun ? 'true' : 'false' }
  { name: 'ENABLE_WORKER_CONSUMPTION', value: 'false' }
  { name: 'ENABLE_LIVE_VIDEO_RENDERING', value: 'false' }
  { name: 'ENABLE_PAID_STUDIO_REQUESTS', value: 'false' }
  { name: 'ENABLE_ONE_CLIP_INTAKE', value: 'false' }
  { name: 'ENABLE_LOCAL_STUDIO_ONE_CLIP', value: 'false' }
  { name: 'VIDEO_PROVIDER', value: 'disabled' }
  { name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }
]
var roleVersions = role == 'render' ? [
  { name: 'STUDIO_FAL_RENDER_SECRET_VERSION', value: renderSecretVersion }
] : [
  { name: 'STUDIO_FAL_BILLING_SECRET_VERSION', value: billingSecretVersion }
  { name: 'STUDIO_FAL_REQUESTS_SECRET_VERSION', value: requestsSecretVersion }
]

resource canary 'Microsoft.App/jobs@2024-03-01' = if (inPlan) {
  name: name
  location: location
  tags: { release: 'v4.4', run: releaseRunId, role: role }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${roleId}': {}
    }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      replicaRetryLimit: 0
      replicaTimeout: 1200
      registries: [{ server: registryServer, identity: roleId }]
      secrets: []
    }
    template: {
      containers: [
        {
          name: 'fal-${role}'
          image: workerImage
          command: ['python']
          args: runEnabled ? (role == 'render' ? renderArgs : settlementArgs) : noSpendArgs
          env: concat(envCommon, roleVersions, r165Env, r168Env)
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
    }
  }
}

output jobInPlan bool = inPlan
output jobId string = inPlan ? resourceId('Microsoft.App/jobs', name) : ''
output roleEnabled bool = inPlan && runEnabled
