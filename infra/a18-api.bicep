// v4.3 synthetic acceptance API. Never redeploys the old API.
// This template alone grants no roles and creates no provider credentials.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
param storageAccountName string
param registryServer string
param apiImage string
param entraTenantId string
param apiClientId string
@maxLength(15)
param ownerIngressIp string = ''
param publishOwnerRoute bool = false
// Separately previewed durable gateway in the same environment. It can
// reach the API while external ingress remains off. Never combine the modes.
param privateOwnerGateway bool = false
param intakePaused bool = true

var appName = 'ca-textvideo-api-priv'
var environmentName = 'cae-textvideo-priv'
var scope = 'r4w-${runId}'
func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
var parts = split(apiImage, '@sha256:')
var digest = last(parts)
var digestValid = length(digest) == 64 && length(parts) == 2 && first(parts) == '${registryServer}/v43/${runId}/api'
var scopeBound = resourceGroup().name == 'rg-textvideo-r4-window'
var inputOk = scopeBound && length(runId) == 12 && empty(nonHex(runId)) && digestValid && empty(nonHex(digest))
var ownerForCheck = empty(ownerIngressIp) ? '192.0.2.1' : ownerIngressIp
var ownerIpOk = !contains(ownerForCheck, ':') && length(split(ownerForCheck, '.')) == 4 && parseCidr('${ownerForCheck}/32').network == ownerIngressIp
var ingressAllowed = publishOwnerRoute && ownerIpOk && !privateOwnerGateway
var gatewayOnly = privateOwnerGateway && !publishOwnerRoute && empty(ownerIngressIp)
var routeModeOk = privateOwnerGateway ? gatewayOnly : (!publishOwnerRoute || ingressAllowed)
var effectiveIntakePaused = intakePaused || !(gatewayOnly || ingressAllowed)

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-textvideo-api-win'
}

resource app 'Microsoft.App/containerApps@2024-03-01' = if (inputOk && routeModeOk) {
  name: appName
  location: location
  tags: {
    release: 'r4-a18'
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
        external: ingressAllowed
        allowInsecure: false
        targetPort: 8000
        transport: 'auto'
        ipSecurityRestrictions: ingressAllowed ? [{
          name: 'owner-only'
          action: 'Allow'
          ipAddressRange: '${ownerIngressIp}/32'
        }] : []
        corsPolicy: ingressAllowed ? {
          allowedOrigins: ['http://localhost:5173']
          allowedMethods: ['GET', 'POST', 'PUT']
          allowedHeaders: ['Authorization', 'Content-Type']
          allowCredentials: false
          maxAge: 600
        } : null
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
            { name: 'AZURE_SYNTHETIC_JOBS_QUEUE', value: scope }
            { name: 'PROJECT_OIDC_ISSUER', value: '${environment().authentication.loginEndpoint}${entraTenantId}/v2.0' }
            { name: 'PROJECT_OIDC_JWKS_URL', value: '${environment().authentication.loginEndpoint}${entraTenantId}/discovery/v2.0/keys' }
            { name: 'PROJECT_OIDC_AUDIENCE', value: apiClientId }
            { name: 'REQUIRE_JOB_API_AUTH', value: 'true' }
            { name: 'ALLOW_UNAUTHENTICATED_DEV', value: 'false' }
            { name: 'STUDIO_INTAKE_PAUSED', value: effectiveIntakePaused ? 'true' : 'false' }
            { name: 'ENABLE_AUTHENTICATED_VIDEO_JOBS', value: 'true' }
            { name: 'ENABLE_PROJECT_ROUTES', value: 'true' }
            { name: 'ENABLE_STUDIO_PROJECT_PICKER', value: 'true' }
            { name: 'ENABLE_VIDEO_DOWNLOADS', value: 'true' }
            { name: 'ENABLE_SYNTHETIC_VIDEO_DISPATCH', value: 'true' }
            { name: 'ENABLE_ONE_CLIP_INTAKE', value: 'false' }
            { name: 'ENABLE_LOCAL_STUDIO_ONE_CLIP', value: 'false' }
            { name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }
            { name: 'VIDEO_PROVIDER', value: 'disabled' }
            { name: 'ENABLE_PAID_FAL_WORKER', value: 'false' }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}
output appInPlan bool = inputOk && routeModeOk
output studioIntakePaused bool = !(inputOk && routeModeOk) || effectiveIntakePaused
