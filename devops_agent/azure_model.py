"""Bicep generation: a pay-per-token model in Azure, for tests and small experiments.

It is asked for by name, and is no part of the normal assets, because every token costs money:
* no API keys: callers sign in with short-lived Entra ID tokens
* GitHub may make the resource, but can't give anyone the right to use it. The owner does that once
* whoever calls the model can't change the resource
* the capacity, in thousands of tokens a minute, is small and has a ceiling, which limits the cost
"""
from __future__ import annotations

from .azure import _BOOTSTRAP
from .k8s import dns_name

_MAIN = """targetScope = 'resourceGroup'

@description('Start of the resource\\'s name. Azure needs a name nobody else has, so more is added')
@minLength(2)
@maxLength(20)
param name string = '__NAME__'

@description('Azure region. gpt-oss-120b is not offered in all of them')
param location string = resourceGroup().location

@description('Model, and the name callers use for it')
param model string = 'gpt-oss-120b'

@description('Version of the model. It never changes by itself')
param modelVersion string = '1'

@description('Thousands of tokens a minute, for all callers together. Azure\\'s own default is 500')
@minValue(1)
@maxValue(10)
param capacity int = 10

var tags = {
  project: name
  generator: 'devops-agent'
}

resource account 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: '${name}-${uniqueString(resourceGroup().id)}'
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    // The address becomes https://NAME.openai.azure.com. Tokens work only with an own address.
    customSubDomainName: '${name}-${uniqueString(resourceGroup().id)}'
    disableLocalAuth: true // no API keys
    allowProjectManagement: true
    publicNetworkAccess: 'Enabled'
  }
}

// gpt-oss-120b can only be deployed if there is a project.
resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: account
  name: name
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {}
}

resource deployment 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: account
  name: model
  sku: {
    name: 'GlobalStandard' // paid by the token. Microsoft may process the text in any country
    capacity: capacity
  }
  properties: {
    model: {
      format: 'OpenAI-OSS'
      name: model
      version: modelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [
    project
  ]
}

output resourceName string = account.name
output baseUrl string = 'https://${account.name}.openai.azure.com/openai/v1'
"""

_ACCESS = """// Run once by the subscription's owner, after main.bicep. It lets one GitHub environment, and if you
// like one person, call the model. Neither can change the resource.
targetScope = 'resourceGroup'

@description('The resourceName that main.bicep gave')
param resourceName string

@description('Subject claim of the GitHub token of the repository that calls the model')
param githubSubject string

@description('Object id of a person who may call the model too. Empty for nobody')
param personId string = ''

// Cognitive Services OpenAI User: the smallest of Azure's own roles that can call a model.
var callerRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')

resource account 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: resourceName
}

resource caller 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${resourceName}-caller'
  location: resourceGroup().location
}

resource github 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: caller
  name: 'github'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: githubSubject
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

resource callerMayCall 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(account.id, caller.id, 'caller')
  scope: account
  properties: {
    principalId: caller.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: callerRole
  }
}

resource personMayCall 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(personId)) {
  name: guid(account.id, personId, 'caller')
  scope: account
  properties: {
    principalId: personId
    principalType: 'User'
    roleDefinitionId: callerRole
  }
}

output clientId string = caller.properties.clientId
output tenantId string = subscription().tenantId
"""

_DEPLOY = """#!/usr/bin/env bash
# Make or change the model's resource. Every token used afterwards costs money.
#   RESOURCE_GROUP=__NAME__-rg ./deploy.sh --preview    shows the changes, makes none
#   RESOURCE_GROUP=__NAME__-rg ./deploy.sh --deploy
set -euo pipefail

mode=${1:-}
group=${RESOURCE_GROUP:?set RESOURCE_GROUP}
here=$(cd "$(dirname "$0")" && pwd)
parameters=(name="${NAME:-__NAME__}")
[ -z "${LOCATION:-}" ] || parameters+=(location="$LOCATION")
[ -z "${CAPACITY:-}" ] || parameters+=(capacity="$CAPACITY")

case "$mode" in
  --preview)
    az deployment group validate --resource-group "$group" --template-file "$here/main.bicep" \\
      --parameters "${parameters[@]}" --output none
    az deployment group what-if --resource-group "$group" --template-file "$here/main.bicep" \\
      --parameters "${parameters[@]}"
    ;;
  --deploy)
    az deployment group create --resource-group "$group" --name "${NAME:-__NAME__}" \\
      --template-file "$here/main.bicep" --parameters "${parameters[@]}" \\
      --query "properties.outputs.{resourceName: resourceName.value, baseUrl: baseUrl.value}" --output json
    ;;
  *)
    echo "usage: deploy.sh --preview | --deploy" >&2
    exit 2
    ;;
esac
"""

_README = """# A model in Azure, paid by the token

`main.bicep` makes the resource and the model, and `deploy.sh` runs it. The owner runs `bootstrap.bicep` once to let GitHub do that, and `access.bicep` once to say who may call the model.

These templates worked on an Azure for Students subscription in Germany West Central on 2 January 2027. Yours may still be refused: only making the model shows that.

## Cost

For gpt-oss-120b, $0.15 per million tokens in and $0.60 out, checked on 1 January 2027. It costs nothing while nobody uses it. There is no free amount.

- **Azure can't stop at an amount you choose.** Budgets only send emails, often a day late.
- **The capacity is the real limit.** At 10, the default and the highest here, the most it can use is 10,000 tokens a minute, or about $8.60 a day. It can't be set higher without changing the template.
- Callers should count their tokens as well, and stop by themselves.

## Who may do what

| Who | May | May not |
|---|---|---|
| The deploying identity in GitHub | Make, change and delete things in this resource group | Give rights to others |
| The calling identity in GitHub | Call the model | Change anything |
| A person, if you name one | Call the model | |

API keys are switched off. The deploying identity has no right to call the model, but it could switch keys on again, so approve its runs with care. Each identity trusts one GitHub environment, and each environment should require your approval.

## Set up, as the owner

In [Azure Cloud Shell](https://shell.azure.com) (Bash). gpt-oss-120b isn't offered in every region, and student subscriptions allow only a few.

```bash
az group create --name __NAME__-rg --location REGION --tags project=__NAME__
az deployment group create --resource-group __NAME__-rg --template-file bootstrap.bicep \\
  --parameters githubSubject='SUBJECT' alertEmail='YOU@EXAMPLE.COM' monthlyBudget=2 --query properties.outputs
```

`SUBJECT` ends in `:environment:azure-model`. The README of the `azure` target says how to find the rest. In the deploying repository, create the environment `azure-model` **with a required reviewer**, and add the outputs as `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID`.

## Make it

```bash
export RESOURCE_GROUP=__NAME__-rg
./deploy.sh --preview
./deploy.sh --deploy
az deployment group create --resource-group __NAME__-rg --template-file access.bicep \\
  --parameters resourceName=RESOURCE githubSubject='SUBJECT OF THE CALLING REPOSITORY' --query properties.outputs
```

Add `personId="$(az ad signed-in-user show --query id --output tsv)"` to call it from your own computer.

## Stop it

```bash
az cognitiveservices account deployment delete --resource-group __NAME__-rg --name RESOURCE --deployment-name gpt-oss-120b
az group delete --name __NAME__-rg
```

The first line stops all use at once. The second removes everything. Azure keeps a deleted resource's name for 48 hours.
"""


def model(name: str) -> dict[str, str]:
    """Return {relative_path: content} for the Bicep files and the script."""
    name = dns_name(name)[:20].strip("-")
    files = {"azure-model/main.bicep": _MAIN, "azure-model/access.bicep": _ACCESS,
             "azure-model/bootstrap.bicep": _BOOTSTRAP, "azure-model/deploy.sh": _DEPLOY,
             "azure-model/README.md": _README}
    return {k: v.replace("__NAME__", name) for k, v in files.items()}
