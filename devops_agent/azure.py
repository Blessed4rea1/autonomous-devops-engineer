"""Bicep generation: run the container on Azure Container Apps.

Aimed at a small service on a student or free subscription:
* scales to zero, so an idle service uses no compute, with at most one replica by default
* a new release gets a candidate address and no traffic until its health check passes
* GitHub signs in with a short-lived token (OIDC), so no Azure password is stored
* the deploying identity has rights on one resource group only
* a daily limit on logs, and budget alerts (which warn, but don't stop spending)
"""
from __future__ import annotations

from .detect import ProjectProfile
from .k8s import DEFAULT_PORT, dns_name

_MAIN = """targetScope = 'resourceGroup'

@description('Service name')
@maxLength(20)
param name string = '__NAME__'

@description('Azure region. Student subscriptions usually allow only a few')
param location string = resourceGroup().location

@description('Public image to run, with a tag or digest that never changes')
param image string

@description('Suffix of the new revision, such as r0123456789')
@maxLength(20)
param revisionSuffix string

@description('Revision that serves users now. Empty on the first deployment')
param liveRevision string = ''

@description('Port the application listens on')
param containerPort int = __PORT__

@description('HTTP path that answers 200 when the service is healthy')
param healthPath string = '/healthz'

@description('Upper limit for scaling, and so for the cost')
@minValue(1)
@maxValue(10)
param maxReplicas int = 1

var newRevision = '${name}--${revisionSuffix}'
var tags = {
  project: name
  generator: 'devops-agent'
}

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${name}-logs'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    workspaceCapping: {
      dailyQuotaGb: json('0.1')
    }
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${name}-env'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Multiple'
      maxInactiveRevisions: 5
      ingress: {
        external: true
        allowInsecure: false
        targetPort: containerPort
        // Users stay on the live revision. deploy.sh moves them after the health check.
        traffic: empty(liveRevision) ? [
          {
            revisionName: newRevision
            weight: 100
            label: 'candidate'
          }
        ] : [
          {
            revisionName: liveRevision
            weight: 100
          }
          {
            revisionName: newRevision
            weight: 0
            label: 'candidate'
          }
        ]
      }
    }
    template: {
      revisionSuffix: revisionSuffix
      containers: [
        {
          name: name
          image: image
          env: [
            {
              name: 'PORT'
              value: string(containerPort)
            }
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: healthPath
                port: containerPort
              }
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: {
                path: healthPath
                port: containerPort
              }
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: maxReplicas
        rules: [
          {
            name: 'http'
            http: {
              metadata: {
                concurrentRequests: '20'
              }
            }
          }
        ]
      }
    }
  }
}

output url string = 'https://${app.properties.configuration.ingress.fqdn}'
output candidateUrl string = 'https://${name}---candidate.${environment.properties.defaultDomain}'
output revision string = newRevision
"""

_BOOTSTRAP = """// Run once by the subscription's owner. It lets one GitHub environment deploy to this resource group.
targetScope = 'resourceGroup'

@description('Service name')
param name string = '__NAME__'

param location string = resourceGroup().location

@description('Subject claim of the GitHub token. README.md says how to find it')
param githubSubject string

@description('Address for the budget emails')
param alertEmail string

@description('Monthly budget, in the currency of the subscription')
param monthlyBudget int = 25

@description('First day of the current month')
param budgetStart string = utcNow('yyyy-MM-01')

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${name}-deployer'
  location: location
}

resource github 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: identity
  name: 'github'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: githubSubject
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

// Contributor, on this resource group only. It can't give rights to others.
resource role 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, identity.id, 'contributor')
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b24988ac-6180-42a0-ab88-20f7382dd24c')
  }
}

resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: '${name}-budget'
  properties: {
    category: 'Cost'
    amount: monthlyBudget
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: budgetStart
    }
    notifications: {
      at20Percent: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 20
        contactEmails: [
          alertEmail
        ]
      }
      at40Percent: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 40
        contactEmails: [
          alertEmail
        ]
      }
      at100Percent: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        contactEmails: [
          alertEmail
        ]
      }
    }
  }
}

output clientId string = identity.properties.clientId
output tenantId string = subscription().tenantId
output subscriptionId string = subscription().subscriptionId
"""

_DEPLOY = """#!/usr/bin/env bash
# Deploy an image, check it on its own address, and only then move users to it.
#   RESOURCE_GROUP=__NAME__-rg ./deploy.sh ghcr.io/OWNER/APP:TAG [--preview]
set -euo pipefail

image=${1:?"usage: deploy.sh IMAGE [--preview]"}
mode=${2:-}
app=${APP_NAME:-__NAME__}
group=${RESOURCE_GROUP:?set RESOURCE_GROUP}
health=${HEALTH_PATH:-/healthz}
attempts=${ATTEMPTS:-30}
pause=${PAUSE:-5}
here=$(cd "$(dirname "$0")" && pwd)
suffix=${REVISION_SUFFIX:-r$(date -u +%y%m%d%H%M%S)}

# The revision that has the users now. Nothing on the first deployment.
live=""
if [ -n "$(az containerapp list --resource-group "$group" --query "[?name=='$app'].name" --output tsv)" ]; then
  live=$(az containerapp ingress traffic show --name "$app" --resource-group "$group" \\
    --query "[?weight==\\`100\\`].revisionName | [0]" --output tsv)
  [ -n "$live" ] || { echo "No single revision has all the traffic. Look at it before you deploy." >&2; exit 1; }
fi

parameters=(name="$app" image="$image" revisionSuffix="$suffix" liveRevision="$live" healthPath="$health")
# Some subscriptions can't run Container Apps in the resource group's own region.
[ -z "${LOCATION:-}" ] || parameters+=(location="$LOCATION")
if [ "$mode" = "--preview" ]; then
  az deployment group what-if --resource-group "$group" --template-file "$here/main.bicep" \\
    --parameters "${parameters[@]}"
  exit 0
fi

az deployment group create --resource-group "$group" --name "$app-$suffix" \\
  --template-file "$here/main.bicep" --parameters "${parameters[@]}" --output none
value() {
  az deployment group show --resource-group "$group" --name "$app-$suffix" \\
    --query "properties.outputs.$1.value" --output tsv
}
candidate=$(value candidateUrl)
revision=$(value revision)

healthy=""
for _ in $(seq 1 "$attempts"); do
  if curl --fail --silent --show-error --max-time 10 --output /dev/null "$candidate$health"; then
    healthy=yes
    break
  fi
  sleep "$pause"
done

if [ -z "$healthy" ]; then
  echo "$revision is not healthy." >&2
  if [ -n "$live" ]; then
    az containerapp revision deactivate --name "$app" --resource-group "$group" --revision "$revision" --output none
    echo "Users were never moved: $live still has all the traffic." >&2
  fi
  exit 1
fi

if [ -n "$live" ] && [ "$live" != "$revision" ]; then
  az containerapp ingress traffic set --name "$app" --resource-group "$group" \\
    --revision-weight "$revision=100" "$live=0" --output none
  echo "Moved all traffic from $live to $revision."
fi
echo "Live: $(value url)"
"""

_README = """# Deploy __NAME__ to Azure Container Apps

`main.bicep` runs the service, `deploy.sh` releases to it, and `bootstrap.bicep` is run once to let GitHub deploy.

## Cost

The service has 0.25 vCPU, 0.5 GiB and at most one replica, and scales to zero when nobody uses it. Container Apps gives 180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million requests free each month, which is 200 hours of running at this size. Check [the prices](https://azure.microsoft.com/pricing/details/container-apps/) and your own subscription first. **Budget alerts only send emails. They don't stop spending.**

## Once: let GitHub deploy

In [Azure Cloud Shell](https://shell.azure.com) (Bash), as the owner of the subscription:

```bash
# Student subscriptions allow only some regions. This lists yours:
az policy assignment list --query "[].parameters.listOfAllowedLocations.value" --output json

for p in Microsoft.App Microsoft.OperationalInsights Microsoft.ManagedIdentity Microsoft.Consumption; do
  az provider register --namespace "$p" --wait
done
az group create --name __NAME__-rg --location REGION --tags project=__NAME__
az deployment group create --resource-group __NAME__-rg --template-file bootstrap.bicep \\
  --parameters githubSubject='SUBJECT' alertEmail='YOU@EXAMPLE.COM' --query properties.outputs
```

`SUBJECT` is what GitHub's token says it is. For a repository created after 15 July 2026 it contains the owner's and the repository's numbers, from `https://api.github.com/repos/OWNER/REPO`:

| Repository | Subject for the environment `azure` |
|---|---|
| Created after 15 July 2026 | `repo:OWNER@OWNER_ID/REPO@REPO_ID:environment:azure` |
| Older | `repo:OWNER/REPO:environment:azure` |

If the sign-in fails, Azure's error shows the subject it received.

Then, in the repository's settings, create the environment `azure`, add yourself as a required reviewer, and add the three outputs as its variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID`. They are names, not passwords.

## Each release

```bash
export RESOURCE_GROUP=__NAME__-rg
./deploy.sh ghcr.io/OWNER/__NAME__:TAG --preview    # shows the changes, makes none
./deploy.sh ghcr.io/OWNER/__NAME__:TAG
```

If Azure answers `MaxNumberOfEnvironmentsInSubExceeded`, your subscription can't run Container Apps in that region. Set `LOCATION` to another allowed one and preview again. Keep it the same for later releases.

The new revision first gets its own address and no users. If its health check fails, it is switched off and the old one keeps all the traffic. The image must be public.

## Remove everything

```bash
az group delete --name __NAME__-rg
```

Only this ends all costs. Look at Cost Management a day or two later.
"""


def container_apps(p: ProjectProfile, name: str) -> dict[str, str]:
    """Return {relative_path: content} for the Bicep files and the release script."""
    name = dns_name(name)[:20].strip("-")
    port = str(p.port or DEFAULT_PORT)
    files = {"azure/main.bicep": _MAIN, "azure/bootstrap.bicep": _BOOTSTRAP,
             "azure/deploy.sh": _DEPLOY, "azure/README.md": _README}
    return {k: v.replace("__NAME__", name).replace("__PORT__", port) for k, v in files.items()}
