// v4.4 private API candidate. Hosted paid defaults off; exact apply is separate.
// This template alone grants no roles and creates no provider credentials.
targetScope = 'resourceGroup'

@allowed(['eastus'])
param location string = 'eastus'
@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
param storageAccountName string
@allowed(['acrv437adb5497afca.azurecr.io'])
param registryServer string
param apiImage string
param entraTenantId string
param apiClientId string
param intakePaused bool = true
@description('Release 5.2 hard stop: STUDIO_INTAKE_PAUSED=all refuses every mutating API request except the owner\'s long-video cancel (the 5.2.1 live stop, which writes finance rows to release holds), and ignores every intake scope. Not a ledger freeze. Audited Admin reads still write access-audit rows; running jobs are not stopped by it.')
param intakeHardStop bool = false
@description('Release 5.2 named intake scopes admitted while intake is paused. Empty opens nothing.')
@allowed([
  ''
  'long-video-quotes'
])
param intakeScopes string = ''
param hostedPaidEnabled bool = false
param hostedPaidReads bool = false
param hostedOwnerId string = ''
param hostedProjectId string = ''
param hostedPermitJobId string = ''
param hostedPermitPromptSha256 string = ''
param hostedPermitCents int = 0
param hostedPermitNotAfter string = ''

var appName = 'ca-textvideo-api-v44-pilot'
var environmentName = 'cae-textvideo-priv'
var scope = 'r4w-${runId}'
func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
func canonicalUuid(v string) bool => length(v) == 36 && v != '00000000-0000-0000-0000-000000000000' && empty(nonHex(replace(v, '-', ''))) && substring(v, 8, 1) == '-' && substring(v, 13, 1) == '-' && substring(v, 18, 1) == '-' && substring(v, 23, 1) == '-' && length(split(v, '-')) == 5
var parts = split(apiImage, '@sha256:')
var digest = last(parts)
var digestValid = length(digest) == 64 && length(parts) == 2 && first(parts) == '${registryServer}/v43/7ba0f1e07b76/api'
var scopeBound = resourceGroup().name == 'rg-textvideo-r4-window'
var inputOk = scopeBound && runId == '441208ae0001' && digestValid && empty(nonHex(digest))
var effectiveIntakePaused = intakePaused || intakeHardStop
var intakePausedValue = intakeHardStop ? 'all' : (effectiveIntakePaused ? 'true' : 'false')
var hostedScopeOk = !(hostedPaidEnabled || hostedPaidReads) || (canonicalUuid(hostedOwnerId) && canonicalUuid(hostedProjectId))
var noPermit = empty(hostedPermitJobId) && empty(hostedPermitPromptSha256) && hostedPermitCents == 0 && empty(hostedPermitNotAfter)
var hasPermit = hostedPaidEnabled && canonicalUuid(hostedPermitJobId) && length(hostedPermitPromptSha256) == 64 && empty(nonHex(hostedPermitPromptSha256)) && hostedPermitCents == 50 && length(hostedPermitNotAfter) == 20 && endsWith(hostedPermitNotAfter, 'Z')
var hostedConfigOk = hostedScopeOk && (noPermit || hasPermit)

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-textvideo-v44-pilot-api'
}

resource app 'Microsoft.App/containerApps@2024-03-01' = if (inputOk && hostedConfigOk) {
  name: appName
  location: location
  tags: {
    release: 'v4.4'
    a18Run: runId
    windowEndUtc: windowEndUtc
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: runtimeEnvironment.id
    configuration: {
      activeRevisionsMode: 'Single'
      secrets: []
      registries: [{ server: registryServer, identity: identity.id }]
      ingress: {
        external: false
        allowInsecure: false
        targetPort: 8000
        transport: 'auto'
      }
    }
    template: {
      containers: [
        {
          name: 'textvideo-api'
          image: apiImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'AZURE_STORAGE_ACCOUNT', value: storageAccountName }
            { name: 'AZURE_JOBS_TABLE', value: 'R4w${runId}' }
            { name: 'AZURE_BLOB_CONTAINER', value: scope }
            // Exact, existing isolated storage aliases required by the one-clip queue guard.
            { name: 'STUDIO_ONE_CLIP_STORAGE_ACCOUNT', value: storageAccountName }
            { name: 'STUDIO_ONE_CLIP_TABLE', value: 'R4w${runId}' }
            { name: 'STUDIO_ONE_CLIP_CONTAINER', value: scope }
            { name: 'AZURE_SYNTHETIC_JOBS_QUEUE', value: scope }
            { name: 'PROJECT_OIDC_ISSUER', value: '${environment().authentication.loginEndpoint}${entraTenantId}/v2.0' }
            { name: 'PROJECT_OIDC_JWKS_URL', value: '${environment().authentication.loginEndpoint}${entraTenantId}/discovery/v2.0/keys' }
            { name: 'PROJECT_OIDC_AUDIENCE', value: apiClientId }
            { name: 'REQUIRE_JOB_API_AUTH', value: 'true' }
            { name: 'ALLOW_UNAUTHENTICATED_DEV', value: 'false' }
            { name: 'STUDIO_INTAKE_PAUSED', value: intakePausedValue }
            { name: 'STUDIO_INTAKE_SCOPES', value: intakeScopes }
            { name: 'ENABLE_AUTHENTICATED_VIDEO_JOBS', value: 'true' }
            { name: 'ENABLE_PROJECT_ROUTES', value: 'true' }
            { name: 'ENABLE_STUDIO_PROJECT_PICKER', value: 'true' }
            { name: 'ENABLE_VIDEO_DOWNLOADS', value: 'true' }
            { name: 'ENABLE_SYNTHETIC_VIDEO_DISPATCH', value: 'false' }
            { name: 'ENABLE_ONE_CLIP_INTAKE', value: 'false' }
            { name: 'ENABLE_LOCAL_STUDIO_ONE_CLIP', value: 'false' }
            { name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }
            { name: 'VIDEO_PROVIDER', value: 'disabled' }
            { name: 'ENABLE_PAID_FAL_WORKER', value: 'false' }
            { name: 'STUDIO_HOSTED_FAL_ENABLED', value: hostedPaidEnabled ? 'true' : 'false' }
            { name: 'STUDIO_HOSTED_FAL_READS', value: hostedPaidReads ? 'true' : 'false' }
            { name: 'STUDIO_HOSTED_FAL_OWNER_ID', value: hostedOwnerId }
            { name: 'STUDIO_HOSTED_FAL_PROJECT_ID', value: hostedProjectId }
            { name: 'STUDIO_HOSTED_FAL_JOB_ID', value: hostedPermitJobId }
            { name: 'STUDIO_HOSTED_FAL_PROMPT_SHA256', value: hostedPermitPromptSha256 }
            { name: 'STUDIO_HOSTED_FAL_APPROVED_CENTS', value: string(hostedPermitCents) }
            { name: 'STUDIO_HOSTED_FAL_NOT_AFTER', value: hostedPermitNotAfter }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}
output appInPlan bool = inputOk && hostedConfigOk
output studioIntakeScopes string = intakeScopes
output studioIntakePaused bool = !(inputOk && hostedConfigOk) || effectiveIntakePaused
output hostedPaidDrafts bool = inputOk && hostedConfigOk && !effectiveIntakePaused && hostedPaidEnabled
