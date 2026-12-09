// 4.4 owner-only Studio in the same private API environment. Paid and synthetic writes default off.
targetScope = 'resourceGroup'

param location string = 'eastus'
@minLength(12)
@maxLength(12)
param cutoverId string
@allowed(['acrv437adb5497afca.azurecr.io'])
param registryServer string
param gatewayImage string
@minLength(36)
@maxLength(36)
param ownerEntraObjectId string
@minLength(36)
@maxLength(36)
param ownerProjectId string
param existingPullIdentityName string
// Independent of the API's intake setting. Stage with this false so only
// signed-in reads are available until the approved single-writer cutover.
param syntheticSubmission bool = false
param hostedPaidSubmission bool = false
// Distinct from the gateway's Entra token object ID: bind hosted receipts to the verified app user.
param hostedAppUserId string = ''

@description('Opt in to fixed redacted R168 status lines. Does not change intake, provider or worker permissions.')
param r168JobTimelineEnabled bool = false

var r168Env = r168JobTimelineEnabled ? [{ name: 'STUDIO_JOB_TIMELINE', value: 'stderr' }] : []

var appName = 'ca-textvideo-studio-owner-v43'
var environmentName = 'cae-textvideo-priv'
func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
func canonicalUuid(v string) bool => length(v) == 36 && v == toLower(v) && length(split(v, '-')) == 5 && empty(nonHex(replace(v, '-', ''))) && substring(v, 8, 1) == '-' && substring(v, 13, 1) == '-' && substring(v, 18, 1) == '-' && substring(v, 23, 1) == '-'
var parts = split(gatewayImage, '@sha256:')
var digest = last(parts)
var imageOk = length(parts) == 2 && first(parts) == '${registryServer}/v43/studio-owner-gateway' && length(digest) == 64 && empty(nonHex(digest))
var bindingOk = canonicalUuid(ownerEntraObjectId) && canonicalUuid(ownerProjectId) && ownerEntraObjectId != '00000000-0000-0000-0000-000000000000' && ownerProjectId != '00000000-0000-0000-0000-000000000000'
var inputOk = resourceGroup().name == 'rg-textvideo-r4-window' && location == 'eastus' && imageOk && bindingOk && length(cutoverId) == 12 && empty(nonHex(cutoverId)) && !empty(existingPullIdentityName)
// Never silently prefer one writer mode over a conflicting input.
var modeOk = !(hostedPaidSubmission && syntheticSubmission) && (!hostedPaidSubmission || (canonicalUuid(hostedAppUserId) && hostedAppUserId != '00000000-0000-0000-0000-000000000000'))
var mode = hostedPaidSubmission ? 'owner-hosted-fal' : (syntheticSubmission ? 'owner-synthetic' : 'owner-reads')

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2025-07-01' existing = {
  name: environmentName
}
resource pullIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: existingPullIdentityName
}
// ARM is create-or-update, not an atomic absent check. Do not apply without
// exact resource ownership/readback and one authorized operator.
resource gateway 'Microsoft.App/containerApps@2025-07-01' = if (inputOk && modeOk) {
  name: appName
  location: location
  tags: {
    release: 'v4.4'
    purpose: 'durable-owner-studio'
    cutoverId: cutoverId
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${pullIdentity.id}': {}
    }
  }
  properties: {
    environmentId: runtimeEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      secrets: []
      registries: [{ server: registryServer, identity: pullIdentity.id }]
      identitySettings: [{ identity: pullIdentity.id, lifecycle: 'None' }]
      ingress: {
        external: true
        allowInsecure: false
        targetPort: 8080
        transport: 'http'
      }
    }
    template: {
      containers: [
        {
          name: 'studio-durable-gateway'
          image: gatewayImage
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: concat([
            { name: 'STUDIO_DURABLE_MODE', value: mode }
            { name: 'STUDIO_OWNER_ENTRA_OBJECT_ID', value: ownerEntraObjectId }
            { name: 'STUDIO_OWNER_PROJECT_ID', value: ownerProjectId }
            { name: 'STUDIO_HOSTED_FAL_OWNER_ID', value: hostedAppUserId }
          ], r168Env)
          probes: [
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8080 }, periodSeconds: 30 }
            { type: 'Readiness', httpGet: { path: '/healthz', port: 8080 }, periodSeconds: 10 }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

output appInPlan bool = inputOk && modeOk
output studioOrigin string = inputOk && modeOk ? 'https://${appName}.${runtimeEnvironment.properties.defaultDomain}' : ''
output appResourceId string = inputOk && modeOk ? resourceId('Microsoft.App/containerApps', appName) : ''
output gatewayMode string = inputOk && modeOk ? mode : 'invalid'
