targetScope = 'resourceGroup'

param location string = resourceGroup().location

@description('FastAPI Container App name')
param backendAppName string = 'ca-textvideo-api-dev'

@description('Existing Container Apps environment')
param containerAppsEnvironmentName string = 'cae-textvideo-dev'

@description('Existing user-assigned managed identity: the old API identity (legacy profile) or the A18 window identity (window profile, in rg-textvideo-r4-window)')
@allowed(['id-textvideo-api-dev', 'id-textvideo-api-win'])
param backendIdentityName string = 'id-textvideo-api-dev'

// R4 A18 round 3 (A25 §5): the window profile. Set to the A18 plan's run ID
// (12 lower-case hex) to deploy the Studio journey into the private window.
// The data scopes are then DERIVED from it (container r4w-<run>, table
// R4w<run>, queue r4w-<run>), so they can't drift from the roles template.
// Empty keeps the legacy profile and its pinned scopes.
@description('A18 run ID (12 lower-case hex) for the window profile; empty for the legacy profile')
@maxLength(12)
param a18RunId string = ''

var runIdNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(a18RunId, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var windowProfile = !empty(a18RunId)
var runIdValid = length(a18RunId) == 12 && empty(runIdNonHex)
// Window profile: run-named disposable scopes (Scott, A18 Q3). Legacy profile: the pinned shared scopes.
var dataScopes = windowProfile ? {
  container: 'r4w-${a18RunId}'
  table: 'R4w${a18RunId}'
  queue: 'r4w-${a18RunId}'
} : {
  container: 'videos'
  table: 'VideoJobs'
  queue: syntheticQueueName
}

@secure()
@description('Optional Key Vault URI of the legacy /jobs bearer token. Empty: no legacy secret is configured and /jobs stays closed (it requires that token)')
param jobsApiTokenSecretUri string = ''

var legacyJobsAuth = !empty(jobsApiTokenSecretUri)

@description('Verified Docker image in Azure Container Registry')
param backendImage string

// R4 (ChatGPT A25-H1): the API image must be the approved registry and
// repository pinned by digest. A tag (or anything else) deploys nothing.
var apiImagePrefix = 'acrtextvideo1794671698.azurecr.io/textvideo-api@sha256:'
var apiImageDigest = last(split(backendImage, '@sha256:'))
var apiImageDigestNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(apiImageDigest, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var apiImageIsPinned = backendImage == '${apiImagePrefix}${apiImageDigest}' && length(apiImageDigest) == 64 && empty(apiImageDigestNonHex)

@description('Entra tenant for signed project-route tokens (single tenant, v2 issuer)')
param entraTenantId string = '773e9051-c546-4b75-9432-90f4f8242660'

@description('API application (client) ID; the aud of an Entra v2.0 access token')
param apiClientId string = 'a5a09b74-aead-455f-9de7-9b844c8a8465'

@description('Entra-authenticated project routes (ENABLE_AUTHENTICATED_VIDEO_JOBS and ENABLE_PROJECT_ROUTES); default off')
@allowed(['false', 'true'])
param enableProjectRoutes string = 'false'

@description('Release 3 one-clip intake route; default off. Effective only with project routes and an owner ID')
@allowed(['false', 'true'])
param enableOneClipIntake string = 'false'

@description('Internal user ID (canonical lowercase UUID) of the only owner allowed to use the one-clip intake; empty disables it')
@maxLength(36)
param oneClipIntakeOwnerId string = ''

@description('R4 A25 Studio journey: synthetic dispatch to the dedicated queue and private downloads; default off. Effective only with project routes on. Paid stays off.')
@allowed(['false', 'true'])
param enableStudioJourney string = 'false'

@description('Dedicated synthetic-only queue. One canonical name shared with synthetic-worker-job.bicep and roles-private.bicep (verdict A25-M4)')
@allowed(['textvideo-synthetic'])
param syntheticQueueName string = 'textvideo-synthetic'

@description('The one browser origin allowed by CORS when the Studio journey is on (Studio runs locally for the owner)')
@allowed(['http://localhost:5173'])
param studioOrigin string = 'http://localhost:5173'

@description('The owner\'s single public IPv4 address (no mask; /32 is applied) allowed through external ingress during the intake window; empty keeps ingress internal-only')
@maxLength(15)
param ownerIngressIp string = ''

// Owner ID: canonical lowercase UUID, or intake stays off. 36 characters, hyphens exactly at
// 8-4-4-4-12, and nothing but lowercase hex digits between them.
var ownerIdForCheck = empty(oneClipIntakeOwnerId) ? '00000000-0000-0000-0000-000000000000' : oneClipIntakeOwnerId
var ownerIdFiveGroups = length(split(ownerIdForCheck, '-')) == 5
var ownerIdParts = split(ownerIdFiveGroups ? ownerIdForCheck : '00000000-0000-0000-0000-000000000000', '-')
var ownerIdNonHex = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(ownerIdForCheck, '-', ''), '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), 'a', ''), 'b', ''), 'c', ''), 'd', ''), 'e', ''), 'f', '')
var ownerIdValid = !empty(oneClipIntakeOwnerId) && length(oneClipIntakeOwnerId) == 36 && ownerIdFiveGroups && length(ownerIdParts[0]) == 8 && length(ownerIdParts[1]) == 4 && length(ownerIdParts[2]) == 4 && length(ownerIdParts[3]) == 4 && length(ownerIdParts[4]) == 12 && empty(ownerIdNonHex)
var intakeOn = enableProjectRoutes == 'true' && enableOneClipIntake == 'true' && ownerIdValid
var journeyOn = enableProjectRoutes == 'true' && enableStudioJourney == 'true' && syntheticQueueName != 'textvideo-jobs'
// R4 (ChatGPT A25-H2): the Studio journey profile can never coexist with the
// R3 paid one-clip intake or the legacy service-token /jobs path. Asking for
// both deploys nothing.
@description('Hard end of the approved private-network window this app belongs to (UTC, YYYY-MM-DDTHH:MM:SSZ). Required for the Studio journey; tagged so the A18 teardown manifest can prove ownership (pre-review M-3).')
@maxLength(20)
param windowEndUtc string = ''

// R4 (A18-H2): the Studio journey runs only as a NEW app in the private
// environment; it is never a same-name redeploy of the old API, which stays
// the rollback target.
var journeyConflict = enableStudioJourney == 'true' && (enableOneClipIntake == 'true' || legacyJobsAuth || containerAppsEnvironmentName != 'cae-textvideo-priv' || backendAppName != 'ca-textvideo-api-priv' || length(windowEndUtc) != 20 || !windowProfile)
// R4 A18 round 3 (A25 §5, H4): the window profile deploys only as the complete
// D11 window app: a valid run ID, the window identity, the private environment
// and name, the Studio journey on, external ingress for exactly the owner's /32,
// and no secret of any kind (journeyConflict refuses the legacy token whenever
// the journey is on). The legacy profile keeps the old identity. Any
// mix deploys nothing.
// R3-07: the window API is pinned to the platform tenant and API client, and windowEndUtc must be shaped
// YYYY-MM-DDTHH:MM:SSZ (padded so a short value fails the positions instead of failing the deployment).
var pinnedTenantId = '773e9051-c546-4b75-9432-90f4f8242660'
var pinnedApiClientId = 'a5a09b74-aead-455f-9de7-9b844c8a8465'
var endPadded = '${windowEndUtc}????????????????????'
var endDigits = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace('${substring(endPadded, 0, 4)}${substring(endPadded, 5, 2)}${substring(endPadded, 8, 2)}${substring(endPadded, 11, 2)}${substring(endPadded, 14, 2)}${substring(endPadded, 17, 2)}', '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', '')
var endShapeValid = length(windowEndUtc) == 20 && empty(endDigits) && substring(endPadded, 4, 1) == '-' && substring(endPadded, 7, 1) == '-' && substring(endPadded, 10, 1) == 'T' && substring(endPadded, 13, 1) == ':' && substring(endPadded, 16, 1) == ':' && substring(endPadded, 19, 1) == 'Z'
var entraPinned = entraTenantId == pinnedTenantId && apiClientId == pinnedApiClientId
var windowProfileValid = endShapeValid && entraPinned && runIdValid && backendIdentityName == 'id-textvideo-api-win' && containerAppsEnvironmentName == 'cae-textvideo-priv' && backendAppName == 'ca-textvideo-api-priv' && journeyOn && externalIngress && length(windowEndUtc) == 20
var profileValid = windowProfile ? windowProfileValid : backendIdentityName == 'id-textvideo-api-dev'
var deployApi = apiImageIsPinned && !journeyConflict && profileValid

// Ingress: exactly one canonical IPv4 address as a /32, or internal-only. Explicitly IPv4: no ':'
// and exactly four dot-separated parts; canonical: the /32 network round-trips to the same text
// (no leading zeros, mask or spaces). parseCidr fails the deployment on a malformed address.
var ownerIpForCheck = empty(ownerIngressIp) ? '192.0.2.1' : ownerIngressIp
var ownerIpIsV4Text = !contains(ownerIpForCheck, ':') && length(split(ownerIpForCheck, '.')) == 4
var ownerCidr = parseCidr(ownerIpIsV4Text ? '${ownerIpForCheck}/32' : '192.0.2.1/32')
var externalIngress = !empty(ownerIngressIp) && ownerIpIsV4Text && ownerCidr.network == ownerIngressIp && ownerCidr.cidr == 32

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: containerAppsEnvironmentName
}

resource backendIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: backendIdentityName
}

resource backendApp 'Microsoft.App/containerApps@2024-03-01' = if (deployApi) {
  name: backendAppName
  location: location
  tags: windowProfile ? { release: 'r4-a18', windowEndUtc: windowEndUtc, a18Run: a18RunId } : (empty(windowEndUtc) ? {} : { release: 'r4-a18', windowEndUtc: windowEndUtc })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${backendIdentity.id}': {}
    }
  }
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      secrets: legacyJobsAuth ? [
        {
          name: 'jobs-api-access-token'
          keyVaultUrl: jobsApiTokenSecretUri
          identity: backendIdentity.id
        }
      ] : []
      registries: [
        {
          server: 'acrtextvideo1794671698.azurecr.io'
          identity: backendIdentity.id
        }
      ]
      ingress: {
        // External only with exactly one owner allow rule; otherwise internal-only.
        external: externalIngress
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
        ipSecurityRestrictions: externalIngress ? [
          {
            name: 'owner-only'
            action: 'Allow'
            ipAddressRange: '${ownerIngressIp}/32'
            description: 'Owner-only window (R3 intake; R4 Studio journey)'
          }
        ] : []
        // R4 A25: Studio calls the API cross-origin from the owner's local Studio.
        // One exact origin, bearer header only, no cookies.
        corsPolicy: journeyOn && externalIngress ? {
          allowedOrigins: [
            studioOrigin
          ]
          allowedMethods: [
            'GET'
            'POST'
            'PUT'
          ]
          allowedHeaders: [
            'Authorization'
            'Content-Type'
          ]
          allowCredentials: false
          maxAge: 600
        } : null
      }
    }
    template: {
      containers: [
        {
          name: 'textvideo-api'
          image: backendImage
          env: concat([
            {
              name: 'REQUIRE_JOB_API_AUTH'
              value: 'true'
            }
            {
              name: 'ALLOW_UNAUTHENTICATED_DEV'
              value: 'false'
            }
            {
              name: 'AZURE_CLIENT_ID'
              value: backendIdentity.properties.clientId
            }
            {
              name: 'AZURE_STORAGE_ACCOUNT'
              value: 'sttextvideo1794671698'
            }
            {
              name: 'AZURE_BLOB_CONTAINER'
              value: dataScopes.container
            }
            {
              name: 'AZURE_JOBS_TABLE'
              value: dataScopes.table
            }
            {
              name: 'PROJECT_OIDC_ISSUER'
              value: 'https://login.microsoftonline.com/${entraTenantId}/v2.0'
            }
            {
              name: 'PROJECT_OIDC_JWKS_URL'
              value: 'https://login.microsoftonline.com/${entraTenantId}/discovery/v2.0/keys'
            }
            {
              name: 'PROJECT_OIDC_AUDIENCE'
              value: apiClientId
            }
            {
              name: 'ENABLE_AUTHENTICATED_VIDEO_JOBS'
              value: enableProjectRoutes
            }
            {
              name: 'ENABLE_PROJECT_ROUTES'
              value: enableProjectRoutes
            }
            {
              name: 'ENABLE_ONE_CLIP_INTAKE'
              value: intakeOn ? 'true' : 'false'
            }
            {
              name: 'ONE_CLIP_INTAKE_OWNER_ID'
              value: intakeOn ? oneClipIntakeOwnerId : ''
            }
          ], windowProfile ? [] : [
            // L-17: only the legacy profile names the shared jobs queue; the window profile never does.
            {
              name: 'AZURE_JOBS_QUEUE'
              value: 'textvideo-jobs'
            }
          ], journeyOn ? [
            // R4 A25: synthetic-only dispatch and private downloads. Every paid
            // switch is absent, so synthetic_dispatch_enabled() stays safe.
            {
              name: 'ENABLE_SYNTHETIC_VIDEO_DISPATCH'
              value: 'true'
            }
            {
              name: 'AZURE_SYNTHETIC_JOBS_QUEUE'
              value: dataScopes.queue
            }
            {
              name: 'ENABLE_VIDEO_DOWNLOADS'
              value: 'true'
            }
          ] : [], legacyJobsAuth ? [
            {
              name: 'API_ACCESS_TOKEN'
              secretRef: 'jobs-api-access-token'
            }
          ] : [])
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

output backendAppId string = deployApi ? backendApp.id : (!apiImageIsPinned ? 'NOT_DEPLOYED_IMAGE_NOT_DIGEST_PINNED' : 'NOT_DEPLOYED_JOURNEY_CONFLICT_INTAKE_LEGACY_OR_NOT_PRIVATE')
// R4 (A25-M4): the queue the API will send to, for the owner script to compare
// with the worker job's read-back. Empty when the journey is off.
// Re-review R4-10: the exact storage target the API is bound to.
output storageTarget object = deployApi ? { account: 'sttextvideo1794671698', table: dataScopes.table, videoContainer: dataScopes.container, syntheticQueue: dataScopes.queue } : {}
output syntheticQueueName string = deployApi && journeyOn ? dataScopes.queue : ''
output a18RunId string = a18RunId
// A18 round 3: which profile these parameters select, and whether it is complete (owner script and tests).
output windowProfile bool = windowProfile
output profileValid bool = profileValid
// R4 A25: the Studio journey is only reachable from the owner's browser when
// external owner-IP ingress (and so CORS) is on as well.
// Re-review R4-11: configuration intent only, and false whenever nothing deploys.
// Pre-review M-3: what this deployment created, for the A18 teardown manifest.
output createdResourceIds array = (deployApi && journeyOn) ? [ backendApp.id ] : []
output windowEndUtc string = windowEndUtc
output studioReachable bool = deployApi && journeyOn && externalIngress
