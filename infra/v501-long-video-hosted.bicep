// Release 5.0.1 hosted long-video test stack for ONE clean test subscription/resource group.
//
// Dark by default: every long-video flag is false, Studio intake is paused, the
// jobs run `--check` only, and no secret value, Fal key or Entra registration is
// created. The 4.6 Studio build, hostname, Entra app and API audience are NOT
// touched; the existing registration is referenced only by tenant and client ID.
//
// Identities (one per process, least privilege):
//   api        Table contributor on the jobs table; blob READ on the private container.
//   worker     Table contributor on jobs + sources; blob write ONLY under */shots/*; no delete.
//   settlement Table contributor on jobs; table READ on sources; no blob access.
//   assembly   Table contributor on jobs; table READ on sources; blob write ONLY */final.mp4; no delete.
// Key Vault secret grants are per secret and applied separately with
// studio-fal-vault-access.bicep (render -> fal-render; settlement -> the two read keys).
// API, Studio and assembly never receive a vault grant.
targetScope = 'resourceGroup'

@allowed(['eastus'])
param location string = 'eastus'
@description('12 lowercase hex characters naming this test run.')
@minLength(12)
@maxLength(12)
param runId string
@description('Full resource ID of the approved clean test resource group (/subscriptions/<id>/resourceGroups/<name>). Binds subscription and group.')
param expectedResourceGroupId string
@description('Approved Entra tenant of that subscription. The deployment refuses any other tenant.')
param expectedTenantId string
@description('Optional one-off private test client job (no storage or vault access). The owner token is set as a job secret just before one start.')
param clientEnabled bool = false
@description('Arguments for the next client start, after the pinned script, e.g. [\'mint\'].')
param clientArgs array = ['--check']
@description('Optional one-off stack setup job: owner enrollment (existing two-person flow) and create-only limits, in THIS stack table only.')
param setupEnabled bool = false
@description('Arguments for the next setup start, after the pinned script, e.g. [\'limits\', \'--project\', \'<id>\', \'--cents\', \'600\', \'--seconds\', \'60\'].')
param setupArgs array = ['--check']
@description('Two or more allowed administrator identity digests (comma-separated) for stack enrollment.')
param adminDigests string = ''
@description('Digest-pinned API image in this stack\'s registry: <acr>.azurecr.io/v501/api@sha256:<64 hex>.')
param apiImage string
@description('Digest-pinned worker image (worker, settlement and assembly roles).')
param workerImage string
@description('Existing 4.6 Entra tenant and API client ID (audience). Referenced, never changed.')
param entraTenantId string
param apiClientId string
@description('Production intake stays closed unless a separate approval opens it for the test.')
param intakePaused bool = true
@description('Enables the long-video API routes (quote, approval, cancel, export) in this stack only.')
param longVideoApiEnabled bool = false
@description('Role to arm for --run. none keeps every job at --check.')
@allowed(['none', 'worker', 'settlement', 'assembly'])
param armedRole string = 'none'
@description('Required on every deployment, no default: names the ledger (table names) every role uses, so a redeploy can never silently switch synthetic and Fal ledgers.')
@allowed(['synthetic', 'fal'])
param provider string
param projectId string = ''
param ownerId string = ''
param quoteId string = ''
param quoteDigest string = ''
@description('Paid worker only: exact approved cents of the bound quote and a UTC cutoff (YYYY-MM-DDTHH:MM:SSZ).')
param approvedCents int = 0
param notAfterUtc string = ''
param renderSecretVersion string = ''
param billingSecretVersion string = ''
param requestsSecretVersion string = ''
@description('Phase 2 only: create the Container Apps environment, API app and jobs. Phase 1 (false) creates network, data, registry and identities so images can be pushed first.')
param deployRuntime bool = false
@description('Phase 1 only: one public IPv4 allowed to push images to the registry (e.g. the Codespace egress IP). Empty keeps the registry private. Must be empty in phase 2.')
param registryPushIp string = ''
@description('Phase 2 only: run the worker job in drain mode (polls accepted shots, never admits, no paid flag or permit). Requires armedRole none.')
param drainWorker bool = false
param r168JobTimelineEnabled bool = true
param logDailyCapGb string = '0.2'

func nonHex(v string) string => reduce(range(0, 16), v, (acc, idx) => replace(acc, substring('0123456789abcdef', idx, 1), ''))
func hexPin(v string, n int) bool => length(v) == n && empty(nonHex(v))
func canonicalUuid(v string) bool => length(v) == 36 && v != '00000000-0000-0000-0000-000000000000' && empty(nonHex(replace(v, '-', ''))) && substring(v, 8, 1) == '-' && substring(v, 13, 1) == '-' && substring(v, 18, 1) == '-' && substring(v, 23, 1) == '-' && length(split(v, '-')) == 5

var registryName = 'acrlv${runId}'
var registryServer = '${registryName}.azurecr.io'
var storageName = 'stlv${runId}'
var vaultName = 'kv-lv-${runId}'
// Provider mode is part of the table names: synthetic and Fal approvals, holds and
// accounting never share a ledger. Switching mode starts on new, empty tables.
var modeTag = provider == 'fal' ? 'F' : 'S'
var jobsTable = 'LvJobs${modeTag}${runId}'
var sourceTable = 'LvSrc${modeTag}${runId}'
var containerName = 'long-video-private'
var envName = 'cae-lv-${runId}'
var tags = { release: 'v5.0.1', run: runId, purpose: 'long-video-test' }

func pinned(image string, server string, repo string) bool => length(split(image, '@sha256:')) == 2 && first(split(image, '@sha256:')) == '${server}/v501/${repo}' && hexPin(last(split(image, '@sha256:')), 64)

var scoped = toLower(resourceGroup().id) == toLower(expectedResourceGroupId) && tenant().tenantId == expectedTenantId && subscription().tenantId == expectedTenantId && hexPin(runId, 12)
var imagesPinned = pinned(apiImage, registryServer, 'api') && pinned(workerImage, registryServer, 'worker')
var bindingOk = canonicalUuid(projectId) && canonicalUuid(ownerId) && canonicalUuid(quoteId) && hexPin(quoteDigest, 64)
var paidWorker = armedRole == 'worker' && provider == 'fal'
var paidOk = !paidWorker || (approvedCents > 0 && length(notAfterUtc) == 20 && endsWith(notAfterUtc, 'Z') && hexPin(renderSecretVersion, 32))
var settleOk = !(armedRole == 'settlement' && provider == 'fal') || (hexPin(billingSecretVersion, 32) && hexPin(requestsSecretVersion, 32))
var armOk = armedRole == 'none' || (deployRuntime && longVideoApiEnabled && bindingOk && paidOk && settleOk)
func ipv4(v string) bool => length(split(v, '.')) == 4 && !contains(v, '/') && empty(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(v, '0', ''), '1', ''), '2', ''), '3', ''), '4', ''), '5', ''), '6', ''), '7', ''), '8', ''), '9', ''), '.', '')) && !startsWith(v, '0.') && !startsWith(v, '10.') && !startsWith(v, '127.') && !startsWith(v, '192.168.') && v != '255.255.255.255'
var pushWindow = !empty(registryPushIp)
var pushIpOk = !pushWindow || ipv4(registryPushIp)
var drainOk = !drainWorker || (deployRuntime && armedRole == 'none' && bindingOk && longVideoApiEnabled && (provider == 'synthetic' || hexPin(renderSecretVersion, 32)))
var phaseOk = deployRuntime ? (imagesPinned && !pushWindow) : (armedRole == 'none' && !longVideoApiEnabled)
var inPlan = scoped && phaseOk && armOk && pushIpOk && drainOk
var runtime = inPlan && deployRuntime

// ---------------------------------------------------------------- monitoring
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = if (inPlan) {
  name: 'log-lv-${runId}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: json(logDailyCapGb) }
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
  }
}

// ---------------------------------------------------------------- network
resource vnet 'Microsoft.Network/virtualNetworks@2023-11-01' = if (inPlan) {
  name: 'vnet-lv-${runId}'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: ['10.51.0.0/16'] }
    subnets: [
      {
        name: 'apps'
        properties: {
          addressPrefix: '10.51.0.0/23'
          delegations: [{ name: 'apps', properties: { serviceName: 'Microsoft.App/environments' } }]
        }
      }
      {
        name: 'endpoints'
        properties: { addressPrefix: '10.51.4.0/24', privateEndpointNetworkPolicies: 'Enabled' }
      }
    ]
  }
}

var endpoints = [
  { name: 'blob', zone: 'privatelink.blob.${environment().suffixes.storage}', group: 'blob' }
  { name: 'table', zone: 'privatelink.table.${environment().suffixes.storage}', group: 'table' }
  { name: 'vault', zone: 'privatelink.vaultcore.azure.net', group: 'vault' }
  { name: 'acr', zone: 'privatelink.azurecr.io', group: 'registry' }
]

resource zones 'Microsoft.Network/privateDnsZones@2020-06-01' = [for e in endpoints: if (inPlan) {
  name: e.zone
  location: 'global'
  tags: tags
}]

resource zoneLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = [for (e, i) in endpoints: if (inPlan) {
  parent: zones[i]
  name: 'link-${runId}'
  location: 'global'
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}]

// ---------------------------------------------------------------- data
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = if (inPlan) {
  name: storageName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  tags: tags
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'None', defaultAction: 'Deny' }
  }
  resource blobService 'blobServices' = {
    name: 'default'
    properties: {
      // Recovery of private artifacts without another submit: deleted or
      // overwritten objects stay restorable for 14 days.
      deleteRetentionPolicy: { enabled: true, days: 14 }
      containerDeleteRetentionPolicy: { enabled: true, days: 14 }
      isVersioningEnabled: true
    }
    resource privateContainer 'containers' = {
      name: containerName
      properties: { publicAccess: 'None' }
    }
  }
  resource tableService 'tableServices' = {
    name: 'default'
    resource jobs 'tables' = {
      name: jobsTable
    }
    resource sources 'tables' = {
      name: sourceTable
    }
  }
}

// No data deletion in this assignment: block resource deletion until a separately approved cleanup.
resource storageLock 'Microsoft.Authorization/locks@2020-05-01' = if (inPlan) {
  name: 'lv-${runId}-no-delete'
  scope: storage
  properties: { level: 'CanNotDelete', notes: 'Release 5.0.1 test data; cleanup needs separate approval.' }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = if (inPlan) {
  name: vaultName
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    enablePurgeProtection: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'None', defaultAction: 'Deny' }
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = if (inPlan) {
  name: registryName
  location: location
  tags: tags
  sku: { name: 'Premium' }
  properties: {
    adminUserEnabled: false
    publicNetworkAccess: pushWindow ? 'Enabled' : 'Disabled'
    networkRuleSet: pushWindow ? { defaultAction: 'Deny', ipRules: [{ action: 'Allow', value: registryPushIp }] } : null
    networkRuleBypassOptions: 'None'
    dataEndpointEnabled: true
  }
}

var endpointTargets = [
  storage.id
  storage.id
  vault.id
  registry.id
]

resource privateEndpoints 'Microsoft.Network/privateEndpoints@2023-11-01' = [for (e, i) in endpoints: if (inPlan) {
  name: 'pe-lv-${e.name}-${runId}'
  location: location
  tags: tags
  properties: {
    subnet: { id: '${vnet.id}/subnets/endpoints' }
    privateLinkServiceConnections: [
      {
        name: e.name
        properties: { privateLinkServiceId: endpointTargets[i], groupIds: [e.group] }
      }
    ]
  }
}]

resource zoneGroups 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-11-01' = [for (e, i) in endpoints: if (inPlan) {
  parent: privateEndpoints[i]
  name: 'default'
  properties: { privateDnsZoneConfigs: [{ name: e.name, properties: { privateDnsZoneId: zones[i].id } }] }
}]

// ---------------------------------------------------------------- identities and grants
var roleNames = ['api', 'worker', 'settlement', 'assembly']
resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for r in roleNames: if (inPlan) {
  name: 'id-lv-${r}-${runId}'
  location: location
  tags: tags
}]

var acrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
var tableContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3')
var tableReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '76199698-9eea-4c19-bc75-cec21354c6b6')
var blobReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1')
var blobContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')

resource pull 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (r, i) in roleNames: if (inPlan) {
  name: guid(registry.id, r, acrPull)
  scope: registry
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: acrPull }
}]

// Jobs table: every role reads/writes its own rows (finance, journal, publication).
resource jobsGrant 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (r, i) in roleNames: if (inPlan) {
  name: guid(storage::tableService::jobs.id, r, tableContributor)
  scope: storage::tableService::jobs
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: tableContributor }
}]

// Source attestations: only the worker writes; settlement and assembly read; the API has no access.
resource sourceWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (inPlan) {
  name: guid(storage::tableService::sources.id, 'worker', tableContributor)
  scope: storage::tableService::sources
  properties: { principalId: identities[1].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: tableContributor }
}
resource sourceRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in [2, 3]: if (inPlan) {
  name: guid(storage::tableService::sources.id, roleNames[i], tableReader)
  scope: storage::tableService::sources
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: tableReader }
}]

resource apiBlobRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (inPlan) {
  name: guid(storage::blobService::privateContainer.id, 'api', blobReader)
  scope: storage::blobService::privateContainer
  properties: { principalId: identities[0].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: blobReader }
}

// Path-conditioned writers (ABAC). Delete is never allowed; writes only under the role's own prefix.
var blobAction = 'Microsoft.Storage/storageAccounts/blobServices/containers/blobs'
var noDelete = '(!(ActionMatches{\'${blobAction}/delete\'}) AND !(ActionMatches{\'${blobAction}/deleteBlobVersion/action\'}))'
var noWrite = '(!(ActionMatches{\'${blobAction}/write\'}) AND !(ActionMatches{\'${blobAction}/add/action\'}))'
var pathKey = '@Resource[Microsoft.Storage/storageAccounts/blobServices/containers/blobs:path]'
var writers = [
  { index: 1, name: 'worker', path: 'long-videos/*/shots/*' }
  { index: 3, name: 'assembly', path: 'long-videos/*/final.mp4' }
]
resource blobWriters 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for w in writers: if (inPlan) {
  name: guid(storage::blobService::privateContainer.id, w.name, blobContributor)
  scope: storage::blobService::privateContainer
  properties: {
    principalId: identities[w.index].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: blobContributor
    conditionVersion: '2.0'
    condition: '${noDelete} AND (${noWrite} OR (${pathKey} StringLike \'${w.path}\'))'
  }
}]

// ---------------------------------------------------------------- runtime
resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = if (runtime) {
  name: envName
  location: location
  tags: tags
  properties: {
    vnetConfiguration: { infrastructureSubnetId: '${vnet.id}/subnets/apps', internal: true }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: { customerId: logs.properties.customerId, sharedKey: logs.listKeys().primarySharedKey }
    }
  }
}

var flag = longVideoApiEnabled ? 'true' : 'false'
var timeline = r168JobTimelineEnabled ? [{ name: 'STUDIO_JOB_TIMELINE', value: 'stderr' }] : []
var limits = [
  { name: 'V50_LONG_VIDEO_MAX_TOTAL_SECONDS', value: '60' }
  { name: 'V50_LONG_VIDEO_MAX_SHOTS', value: '6' }
  { name: 'V50_LONG_VIDEO_MAX_CONCURRENCY', value: '1' }
  { name: 'V50_LONG_VIDEO_MAX_CENTS', value: '600' }
]
var storageEnv = [
  { name: 'AZURE_STORAGE_ACCOUNT', value: storageName }
  { name: 'AZURE_JOBS_TABLE', value: jobsTable }
  { name: 'V50_LONG_VIDEO_CONTAINER', value: containerName }
  { name: 'V50_LONG_VIDEO_EXPORT_MAX_BYTES', value: '536870912' }
]
var closedLegacy = [
  { name: 'ENABLE_ONE_CLIP_INTAKE', value: 'false' }
  { name: 'ENABLE_LOCAL_STUDIO_ONE_CLIP', value: 'false' }
  { name: 'ENABLE_PAID_FAL_WORKER', value: 'false' }
  { name: 'ENABLE_FAL_ONE_CLIP', value: 'false' }
  { name: 'STUDIO_HOSTED_FAL_ENABLED', value: 'false' }
  { name: 'STUDIO_HOSTED_FAL_WORKER', value: 'false' }
  { name: 'STUDIO_HOSTED_FAL_SETTLEMENT', value: 'false' }
  { name: 'VIDEO_PROVIDER', value: 'disabled' }
  { name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }
]

resource api 'Microsoft.App/containerApps@2024-03-01' = if (runtime) {
  dependsOn: [pull, jobsGrant, apiBlobRead]
  name: 'ca-lv-api-${runId}'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[0].id}': {} } }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      secrets: []
      registries: [{ server: registryServer, identity: identities[0].id }]
      ingress: { external: false, allowInsecure: false, targetPort: 8000, transport: 'auto' }
    }
    template: {
      containers: [
        {
          name: 'textvideo-api'
          image: apiImage
          // Same entry point as the image CMD, minus uvicorn's access log: its
          // request lines are not part of the redacted timeline and are not forwarded.
          command: ['uvicorn']
          args: ['main:app', '--host', '0.0.0.0', '--port', '8000', '--no-access-log']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat([
            { name: 'AZURE_CLIENT_ID', value: identities[0].properties.clientId }
            { name: 'PROJECT_OIDC_ISSUER', value: '${environment().authentication.loginEndpoint}${entraTenantId}/v2.0' }
            { name: 'PROJECT_OIDC_JWKS_URL', value: '${environment().authentication.loginEndpoint}${entraTenantId}/discovery/v2.0/keys' }
            { name: 'PROJECT_OIDC_AUDIENCE', value: apiClientId }
            { name: 'REQUIRE_JOB_API_AUTH', value: 'true' }
            { name: 'ALLOW_UNAUTHENTICATED_DEV', value: 'false' }
            { name: 'ENABLE_AUTHENTICATED_VIDEO_JOBS', value: 'true' }
            { name: 'ENABLE_PROJECT_ROUTES', value: 'true' }
            { name: 'STUDIO_INTAKE_PAUSED', value: intakePaused ? 'true' : 'false' }
            { name: 'ENABLE_V50_LONG_VIDEO_QUOTES', value: flag }
            { name: 'ENABLE_V50_LONG_VIDEO_RESERVATIONS', value: flag }
            { name: 'ENABLE_V50_LONG_VIDEO_EXPORT', value: flag }
          ], storageEnv, limits, closedLegacy, timeline)
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

func roleFlags(armed string, role string) array => [
  { name: 'ENABLE_V50_LONG_VIDEO_WORKER', value: armed == role && role == 'worker' ? 'true' : 'false' }
  { name: 'ENABLE_V50_LONG_VIDEO_SETTLEMENT', value: armed == role && role == 'settlement' ? 'true' : 'false' }
  { name: 'ENABLE_V50_LONG_VIDEO_ASSEMBLY', value: armed == role && role == 'assembly' ? 'true' : 'false' }
]

var jobRoles = [
  { name: 'worker', index: 1 }
  { name: 'settlement', index: 2 }
  { name: 'assembly', index: 3 }
]

resource jobs 'Microsoft.App/jobs@2024-03-01' = [for j in jobRoles: if (runtime) {
  dependsOn: [pull, jobsGrant, sourceWrite, sourceRead, blobWriters]
  name: 'job-lv-${j.name}-${runId}'
  location: location
  tags: union(tags, { role: j.name })
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[j.index].id}': {} } }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      // A failed run is never retried by the platform; the journal decides what may resume.
      replicaRetryLimit: 0
      replicaTimeout: 3600
      registries: [{ server: registryServer, identity: identities[j.index].id }]
      secrets: []
    }
    template: {
      containers: [
        {
          name: 'long-video-${j.name}'
          image: workerImage
          command: ['python']
          args: ['long_video_worker.py', '--role', j.name, armedRole == j.name || (drainWorker && j.name == 'worker') ? '--run' : '--check']
          resources: { cpu: json(j.name == 'assembly' ? '2.0' : '0.5'), memory: j.name == 'assembly' ? '4Gi' : '1Gi' }
          env: concat([
            { name: 'AZURE_CLIENT_ID', value: identities[j.index].properties.clientId }
            { name: 'V50_LONG_VIDEO_ROLE', value: j.name }
            { name: 'V50_LONG_VIDEO_SOURCE_TABLE', value: sourceTable }
            { name: 'ENABLE_V50_LONG_VIDEO_QUOTES', value: flag }
            { name: 'ENABLE_V50_LONG_VIDEO_RESERVATIONS', value: flag }
            { name: 'ENABLE_V50_LONG_VIDEO_EXPORT', value: 'false' }
            { name: 'STUDIO_INTAKE_PAUSED', value: intakePaused ? 'true' : 'false' }
            { name: 'V50_LONG_VIDEO_PROJECT_ID', value: projectId }
            { name: 'V50_LONG_VIDEO_OWNER_ID', value: ownerId }
            { name: 'V50_LONG_VIDEO_QUOTE_ID', value: quoteId }
            { name: 'V50_LONG_VIDEO_QUOTE_DIGEST', value: quoteDigest }
            { name: 'V50_LONG_VIDEO_RUN_BUDGET_S', value: '3300' }
          ], roleFlags(drainWorker ? 'worker' : armedRole, j.name), storageEnv, closedLegacy, timeline,
            j.name == 'assembly' ? [] : [{ name: 'V50_LONG_VIDEO_PROVIDER', value: provider }],
            j.name == 'worker' && drainWorker ? [{ name: 'V50_LONG_VIDEO_DRAIN', value: 'true' }] : [],
            j.name == 'worker' && provider == 'fal' ? [
              { name: 'ENABLE_V50_LONG_VIDEO_PAID_SUBMIT', value: paidWorker ? 'true' : 'false' }
              { name: 'V50_LONG_VIDEO_APPROVED_CENTS', value: string(approvedCents) }
              { name: 'V50_LONG_VIDEO_NOT_AFTER', value: notAfterUtc }
              { name: 'STUDIO_FAL_VAULT_NAME', value: vaultName }
              { name: 'STUDIO_FAL_RENDER_CLIENT_ID', value: identities[1].properties.clientId }
              { name: 'STUDIO_FAL_SETTLEMENT_CLIENT_ID', value: identities[2].properties.clientId }
              { name: 'STUDIO_FAL_RENDER_SECRET_VERSION', value: renderSecretVersion }
            ] : [],
            j.name == 'settlement' && provider == 'fal' ? [
              { name: 'STUDIO_FAL_VAULT_NAME', value: vaultName }
              { name: 'STUDIO_FAL_RENDER_CLIENT_ID', value: identities[1].properties.clientId }
              { name: 'STUDIO_FAL_SETTLEMENT_CLIENT_ID', value: identities[2].properties.clientId }
              { name: 'STUDIO_FAL_BILLING_SECRET_VERSION', value: billingSecretVersion }
              { name: 'STUDIO_FAL_REQUESTS_SECRET_VERSION', value: requestsSecretVersion }
            ] : [])
        }
      ]
    }
  }
}]

// guardPassed=false means NOTHING in this deployment was created or changed, and an
// existing stack keeps its previous settings. Never read the outputs below as the
// live state: read the actual app and job configuration back (runbook §3).
resource clientIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (inPlan && clientEnabled) {
  name: 'id-lv-client-${runId}'
  location: location
  tags: tags
}

// Image pull only: the client has no storage, table or vault grant.
resource clientPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (inPlan && clientEnabled) {
  name: guid(registry.id, 'client', acrPull)
  scope: registry
  properties: { principalId: clientIdentity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: acrPull }
}

resource clientJob 'Microsoft.App/jobs@2024-03-01' = if (runtime && clientEnabled) {
  name: 'job-lv-client-${runId}'
  location: location
  tags: union(tags, { role: 'client' })
  dependsOn: [clientPull]
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${clientIdentity.id}': {} } }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaRetryLimit: 0
      replicaTimeout: 300
      registries: [{ server: registryServer, identity: clientIdentity.id }]
      // Placeholder only. The owner token replaces it with `az containerapp job secret set`
      // just before one start and is reset to the placeholder right after. Every
      // redeploy also resets it. The client refuses the placeholder.
      #disable-next-line use-secure-value-for-secure-inputs
      secrets: [{ name: 'owner-token', value: 'unset' }] // non-credential placeholder
    }
    template: {
      containers: [
        {
          name: 'long-video-client'
          image: workerImage
          command: ['python']
          args: concat(['long_video_client.py'], clientArgs)   // script pinned
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'LV_API_BASE', value: 'https://${api.properties.configuration.ingress.fqdn}' }
            { name: 'V50_LONG_VIDEO_PROJECT_ID', value: projectId }
            { name: 'LV_OWNER_TOKEN', secretRef: 'owner-token' }
          ]
        }
      ]
    }
  }
}

resource setupIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (inPlan && setupEnabled) {
  name: 'id-lv-setup-${runId}'
  location: location
  tags: tags
}

// Setup writes only this stack's mode-specific jobs table (enrollment rows and limits).
resource setupPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (inPlan && setupEnabled) {
  name: guid(registry.id, 'setup', acrPull)
  scope: registry
  properties: { principalId: setupIdentity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: acrPull }
}
resource setupTable 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (inPlan && setupEnabled) {
  name: guid(storage::tableService::jobs.id, 'setup', tableContributor)
  scope: storage::tableService::jobs
  properties: { principalId: setupIdentity.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: tableContributor }
}

resource setupJob 'Microsoft.App/jobs@2024-03-01' = if (runtime && setupEnabled) {
  name: 'job-lv-setup-${runId}'
  location: location
  tags: union(tags, { role: 'setup' })
  dependsOn: [setupPull, setupTable]
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${setupIdentity.id}': {} } }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      replicaRetryLimit: 0
      replicaTimeout: 300
      registries: [{ server: registryServer, identity: setupIdentity.id }]
      // Placeholders, replaced per start with `az containerapp job secret set` and reset after.
      #disable-next-line use-secure-value-for-secure-inputs
      secrets: [{ name: 'admin-token', value: 'unset' }, { name: 'owner-token', value: 'unset' }] // placeholders
    }
    template: {
      containers: [
        {
          name: 'long-video-setup'
          image: workerImage
          command: ['python']
          args: concat(['long_video_stack_setup.py'], setupArgs)   // script pinned
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'ENABLE_V50_LONG_VIDEO_SETUP', value: 'true' }
            { name: 'AZURE_CLIENT_ID', value: setupIdentity.properties.clientId }
            { name: 'AZURE_STORAGE_ACCOUNT', value: storageName }
            { name: 'AZURE_JOBS_TABLE', value: jobsTable }
            { name: 'PROJECT_OIDC_ISSUER', value: '${environment().authentication.loginEndpoint}${entraTenantId}/v2.0' }
            { name: 'PROJECT_OIDC_JWKS_URL', value: '${environment().authentication.loginEndpoint}${entraTenantId}/discovery/v2.0/keys' }
            { name: 'PROJECT_OIDC_AUDIENCE', value: apiClientId }
            { name: 'LV_ADMIN_DIGESTS', value: adminDigests }
            { name: 'LV_ADMIN_TOKEN', secretRef: 'admin-token' }
            { name: 'LV_OWNER_TOKEN', secretRef: 'owner-token' }
          ]
        }
      ]
    }
  }
}

// ---------------------------------------------------------------- outputs
output guardPassed bool = inPlan
output runtimeDeployed bool = runtime
output registryPushWindowOpen bool = inPlan && pushWindow
output requestedArmedRole string = runtime ? armedRole : 'not-applied'
output requestedPaidSubmit bool = runtime && paidWorker
output requestedIntakePaused bool = intakePaused
output jobsTable string = jobsTable
output registryServer string = registryServer
output storageAccount string = storageName
output vaultName string = vaultName
output renderPrincipalId string = inPlan ? identities[1].properties.principalId : ''
output settlementPrincipalId string = inPlan ? identities[2].properties.principalId : ''
