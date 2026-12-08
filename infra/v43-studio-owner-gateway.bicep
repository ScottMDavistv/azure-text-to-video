// v4.3 TEMPORARY owner-only Studio entry (read-only gateway).
//
// Creates exactly one Container App, ca-textvideo-studio-owner-v43, in the
// existing environment cae-textvideo-priv. It does not touch the API, worker,
// registry, storage, network, Entra or any role assignment, and it creates
// no secret. Applying it needs its own approval; nothing here is applied.
//
// Create-only and closeout: run scripts/v43_studio_gateway_lifecycle.py
// "preflight" first (the target must be absent and the what-if must show this
// app as the only Create), and "predelete" before removing it (resource ID,
// run tag and creation time must match the ownership record). The window end
// is enforced by the gateway itself (STUDIO_ENTRY_EXPIRES_UTC); it does not
// delete the app. See docs/release-4.3-studio-owner-gateway.md, "Closeout".
//
// Deployment bindings that must be read back and supplied by the owner:
//   ownerEntraObjectId  the signed-in owner's Entra object ID (token "oid")
//                       in tenant 773e9051-...; NOT the legacy 4.1 app user ID
//   ownerProjectId      the one existing project this entry may read
//   ownerIngressIp      the owner PC's public IPv4 (/32 allow rule)
//   pullIdentityName    an EXISTING user-assigned identity that already holds
//                       AcrPull on the registry; attached with lifecycle None,
//                       so the gateway container can never obtain its tokens
//   gatewayImage        <registryServer>/v43/studio-owner-gateway@sha256:<digest>
targetScope = 'resourceGroup'

param location string = resourceGroup().location
@minLength(12)
@maxLength(12)
param runId string
@minLength(20)
@maxLength(20)
param windowEndUtc string
param registryServer string
param gatewayImage string
@minLength(36)
@maxLength(36)
param ownerEntraObjectId string
@minLength(36)
@maxLength(36)
param ownerProjectId string
@maxLength(15)
param ownerIngressIp string
param pullIdentityName string

var appName = 'ca-textvideo-studio-owner-v43'
var environmentName = 'cae-textvideo-priv'
func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
func canonicalUuid(v string) bool => length(v) == 36 && v == toLower(v) && length(split(v, '-')) == 5 && empty(nonHex(replace(v, '-', ''))) && substring(v, 8, 1) == '-' && substring(v, 13, 1) == '-' && substring(v, 18, 1) == '-' && substring(v, 23, 1) == '-'
var parts = split(gatewayImage, '@sha256:')
var digest = last(parts)
var imageOk = length(parts) == 2 && first(parts) == '${registryServer}/v43/studio-owner-gateway' && length(digest) == 64 && empty(nonHex(digest))
var scopeOk = resourceGroup().name == 'rg-textvideo-r4-window'
var bindingOk = canonicalUuid(ownerEntraObjectId) && canonicalUuid(ownerProjectId) && ownerEntraObjectId != '00000000-0000-0000-0000-000000000000' && ownerProjectId != '00000000-0000-0000-0000-000000000000'
var ipForCheck = empty(ownerIngressIp) ? '192.0.2.1' : ownerIngressIp
var ipOk = !empty(ownerIngressIp) && !contains(ipForCheck, ':') && length(split(ipForCheck, '.')) == 4 && parseCidr('${ipForCheck}/32').network == ownerIngressIp
var windowOk = length(windowEndUtc) == 20 && endsWith(windowEndUtc, 'Z') && substring(windowEndUtc, 10, 1) == 'T'
var runOk = length(runId) == 12 && empty(nonHex(runId))
var inputOk = scopeOk && imageOk && bindingOk && ipOk && windowOk && runOk && !empty(pullIdentityName)

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2025-07-01' existing = {
  name: environmentName
}
resource pullIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: pullIdentityName
}

resource gateway 'Microsoft.App/containerApps@2025-07-01' = if (inputOk) {
  name: appName
  location: location
  tags: {
    release: 'v4.3'
    purpose: 'temporary-owner-studio-read-only'
    gatewayRun: runId
    windowEndUtc: windowEndUtc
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
      // Image pull only. Lifecycle None keeps the identity away from the container.
      identitySettings: [{ identity: pullIdentity.id, lifecycle: 'None' }]
      registries: [{ server: registryServer, identity: pullIdentity.id }]
      ingress: {
        external: true
        allowInsecure: false
        targetPort: 8080
        transport: 'http'
        ipSecurityRestrictions: [{
          name: 'owner-only'
          action: 'Allow'
          ipAddressRange: '${ownerIngressIp}/32'
        }]
        // Same-origin Studio: no CORS policy.
      }
    }
    template: {
      containers: [
        {
          name: 'studio-owner-gateway'
          image: gatewayImage
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'STUDIO_OWNER_ENTRA_OBJECT_ID', value: ownerEntraObjectId }
            { name: 'STUDIO_OWNER_PROJECT_ID', value: ownerProjectId }
            { name: 'STUDIO_ENTRY_EXPIRES_UTC', value: windowEndUtc }
          ]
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

output appInPlan bool = inputOk
output studioOrigin string = inputOk ? 'https://${appName}.${runtimeEnvironment.properties.defaultDomain}' : ''
output appResourceId string = inputOk ? resourceId('Microsoft.App/containerApps', appName) : ''
