// R206, R207: the key service as a private container app. Independently approved preview/apply. This template grants no role
// and creates no identity, secret, network rule or public address. Without its vault rights
// (studio-fal-vault-key-service.bicep) the service can answer, but can write nothing.
targetScope = 'resourceGroup'

@allowed(['eastus'])
param location string = 'eastus'
param appName string = 'ca-vr-prod-fal-keys'
param environmentName string = 'cae-textvideo-priv'
@allowed(['acrv437adb5497afca.azurecr.io'])
param registryServer string
@description('The approved image by digest: registry/repository@sha256:...')
param image string
@description('Resource ID of the service\'s own managed identity; used by no other program')
param identityResourceId string
@description('Client ID of the same identity')
param identityClientId string
@description('https://<vault>.vault.azure.net')
param vaultUrl string
@description('The ledger writer\'s settings, exactly as the other callers have them; none of them is a secret')
param ledgerSettings {
  LEDGER_WRITER_URL: string
  LEDGER_WRITER_AUDIENCE: string
  LEDGER_ACCOUNT_FP: string
  LEDGER_ENVIRONMENT: string
  LEDGER_INVENTORY_DIGEST: string
  LEDGER_INVENTORY_JSON: string
}
@description('Explicit opt-in. False deploys nothing.')
param activate bool = false

var parts = split(image, '@sha256:')
var accepted = activate && length(parts) == 2 && length(last(parts)) == 64 && startsWith(image, '${registryServer}/') && startsWith(vaultUrl, 'https://') && endsWith(vaultUrl, '.vault.azure.net')

resource runtimeEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource keys 'Microsoft.App/containerApps@2024-03-01' = if (accepted) {
  name: appName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityResourceId}': {}
    }
  }
  properties: {
    managedEnvironmentId: runtimeEnvironment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false // inside the environment only
        targetPort: 8080
        transport: 'http'
        allowInsecure: false
      }
      registries: [
        {
          server: registryServer
          identity: identityResourceId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'keys'
          image: image
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: concat(
            [
              { name: 'FAL_KEY_SERVICE', value: '1' }
              { name: 'FAL_KEY_VAULT_URL', value: vaultUrl }
              { name: 'AZURE_CLIENT_ID', value: identityClientId }
            ],
            map(items(ledgerSettings), s => { name: s.key, value: s.value })
          )
        }
      ]
      // One copy at most: the one-time key pairs live in its memory. None while nobody replaces a key.
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

output deployed bool = accepted
