targetScope = 'resourceGroup'

param location string = resourceGroup().location

@description('FastAPI Container App name')
param backendAppName string = 'ca-textvideo-api-dev'

@description('Existing Container Apps environment')
param containerAppsEnvironmentName string = 'cae-textvideo-dev'

@description('Existing user-assigned managed identity')
param backendIdentityName string = 'id-textvideo-api-dev'

@description('Key Vault secret URI holding a high-entropy legacy jobs API bearer token; required for secure deployment.')
@minLength(1)
@secure()
param jobsApiTokenSecretUri string

@description('Verified Docker image in Azure Container Registry')
param backendImage string = 'acrtextvideo1794671698.azurecr.io/textvideo-api:9c8fa57d1442ba15e89d81214142aeb9c5da4fc7'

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

@description('Internal user ID of the only owner allowed to use the one-clip intake; empty disables it')
param oneClipIntakeOwnerId string = ''

@description('Single owner IPv4 CIDR allowed through external ingress during the intake window; empty keeps ingress internal-only')
param ownerIngressCidr string = ''

var intakeOn = enableProjectRoutes == 'true' && enableOneClipIntake == 'true' && !empty(oneClipIntakeOwnerId)
var externalIngress = !empty(ownerIngressCidr)

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: containerAppsEnvironmentName
}

resource backendIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: backendIdentityName
}

resource backendApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: backendAppName
  location: location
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
      secrets: [
        {
          name: 'jobs-api-access-token'
          keyVaultUrl: jobsApiTokenSecretUri
          identity: backendIdentity.id
        }
      ]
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
            ipAddressRange: ownerIngressCidr
            description: 'Release 3 intake window; remove after the one job'
          }
        ] : []
      }
    }
    template: {
      containers: [
        {
          name: 'textvideo-api'
          image: backendImage
          env: [
            {
              name: 'REQUIRE_JOB_API_AUTH'
              value: 'true'
            }
            {
              name: 'ALLOW_UNAUTHENTICATED_DEV'
              value: 'false'
            }
            {
              name: 'API_ACCESS_TOKEN'
              secretRef: 'jobs-api-access-token'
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
              value: 'videos'
            }
            {
              name: 'AZURE_JOBS_TABLE'
              value: 'VideoJobs'
            }
            {
              name: 'AZURE_JOBS_QUEUE'
              value: 'textvideo-jobs'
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
          ]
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

output backendAppId string = backendApp.id
