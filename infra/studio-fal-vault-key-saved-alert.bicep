// R212: one email to ADMIN for each saved Fal key. Independently approved preview/apply; the default deploys nothing.
// The ledger writes one lasting notice with each save, and with a save whose answer was lost. The key service says it in the log
// at once; if it could not, the balance reader does at its next run. Each notice has its own number, and the number splits the
// result: every saved version is an alert of its own. A notice can be said twice, never not at all. That an email really
// arrives is proven at the install, with ADMIN's inbox. Cost to be confirmed before it is applied.
targetScope = 'resourceGroup'

param location string = 'eastus'
@description('Existing Log Analytics workspace that receives the key service\'s console log')
param workspaceName string
@description('Existing Azure Monitor action group with ADMIN\'s email address')
param actionGroupResourceId string
@description('The table and its text column, as the workspace really has them; to be read before this is applied')
@allowed(['ContainerAppConsoleLogs_CL/Log_s', 'ContainerAppConsoleLogs/Log'])
param source string
@description('Explicit opt-in. False deploys nothing.')
param activate bool = false

var table = split(source, '/')[0]
var column = split(source, '/')[1]

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
}

resource keySaved 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = if (activate) {
  name: 'video-render-fal-key-saved'
  location: location
  kind: 'LogAlert'
  properties: {
    displayName: 'Video Render Tool: a Fal key was saved'
    description: 'A new version of one of the four Fal keys was saved from Studio, or the answer to a save was lost. If that was not you, press Stop in Studio and end the key in Fal.'
    enabled: true
    severity: 3
    evaluationFrequency: 'PT5M'
    windowSize: 'PT5M'
    scopes: [workspace.id]
    autoMitigate: false
    criteria: {
      allOf: [
        {
          query: '${table} | where ${column} has "fal-key-" | extend line = parse_json(${column}) | where tostring(line.event) in ("fal-key-saved", "fal-key-unclear") and isnotempty(tostring(line.notice)) | project TimeGenerated, purpose = tostring(line.purpose), notice = tostring(line.notice)'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          dimensions: [
            {
              name: 'purpose'
              operator: 'Include'
              values: ['*']
            }
            {
              name: 'notice'
              operator: 'Include'
              values: ['*']
            }
          ]
          failingPeriods: {
            minFailingPeriodsToAlert: 1
            numberOfEvaluationPeriods: 1
          }
        }
      ]
    }
    actions: {
      actionGroups: [actionGroupResourceId]
    }
  }
}

output alertDeployed bool = activate
