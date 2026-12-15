#!/usr/bin/env bash
# One-time setup: lets GitHub Actions deploy the studio to the VM.
#
#   Run where `az` is signed in to the studio's directory, e.g. after
#     az login --tenant <the studio's tenant id>
#   Usage: ./infra/setup-github-deploy.sh
#
# Creates an app registration that trusts only GitHub Actions runs on this
# repository's deploy branch (OpenID Connect: no password or key is created),
# and allows it to manage virtual machines in the studio's resource group and
# nothing else. Then saves its IDs as GitHub repository secrets with `gh`, or
# prints them for you to add by hand. Safe to re-run.
#
# To undo: az ad app delete --id <AZURE_CLIENT_ID>
set -euo pipefail

REPO="${REPO:-digitalshare/AzureStudio}"
BRANCH="${BRANCH:-claude/optimistic-goodall-s1t0yz}"
RESOURCE_GROUP="${RESOURCE_GROUP:-azurestudio-rg}"
APP_NAME="${APP_NAME:-azurestudio-github-deploy}"
ROLE="Virtual Machine Contributor"

command -v az >/dev/null || { echo "Azure CLI not found."; exit 1; }
az account show >/dev/null 2>&1 || { echo "Not signed in. Run: az login"; exit 1; }
TENANT_ID="$(az account show --query tenantId -o tsv)"
SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
echo "Subscription: $(az account show --query name -o tsv)"
SCOPE="$(az group show -n "$RESOURCE_GROUP" --query id -o tsv)" || {
  echo "Resource group $RESOURCE_GROUP not found in this subscription. Sign in to the studio's tenant first."
  exit 1
}

APP_ID="$(az ad app list --display-name "$APP_NAME" --query '[0].appId' -o tsv)"
if [ -z "$APP_ID" ]; then
  APP_ID="$(az ad app create --display-name "$APP_NAME" --query appId -o tsv)"
  echo "Created app registration $APP_NAME"
fi
SP_ID="$(az ad sp show --id "$APP_ID" --query id -o tsv 2>/dev/null || true)"
[ -n "$SP_ID" ] || SP_ID="$(az ad sp create --id "$APP_ID" --query id -o tsv)"

# GitHub identifies the repository to Azure by its owner's and its own numeric
# IDs, e.g. repo:owner@123/name@456:ref:refs/heads/main, so look them up.
if [ -z "${SUBJECT:-}" ]; then
  IDS="$(gh api "repos/$REPO" --jq '"\(.owner.id) \(.id)"' 2>/dev/null || true)"
  if [ -z "$IDS" ]; then
    echo "Could not look up $REPO with the GitHub CLI. Sign in with 'gh auth login', or set SUBJECT to the"
    echo "subject claim shown in the failed workflow run's 'Sign in to Azure' step, then re-run."
    exit 1
  fi
  OWNER_ID="${IDS% *}"; REPO_ID="${IDS#* }"
  SUBJECT="repo:${REPO%%/*}@$OWNER_ID/${REPO#*/}@$REPO_ID:ref:refs/heads/$BRANCH"
fi
CRED_NAME="github-$(printf %s "$BRANCH" | tr -c 'A-Za-z0-9-' '-' | cut -c1-100)"
CRED_JSON="{\"name\":\"$CRED_NAME\",\"issuer\":\"https://token.actions.githubusercontent.com\",\"subject\":\"$SUBJECT\",\"audiences\":[\"api://AzureADTokenExchange\"]}"
CURRENT="$(az ad app federated-credential list --id "$APP_ID" --query "[?name=='$CRED_NAME'].subject | [0]" -o tsv)"
if [ -z "$CURRENT" ]; then
  az ad app federated-credential create --id "$APP_ID" -o none --parameters "$CRED_JSON"
  echo "Trusted GitHub Actions runs on $REPO, branch $BRANCH"
elif [ "$CURRENT" != "$SUBJECT" ]; then
  az ad app federated-credential update --id "$APP_ID" --federated-credential-id "$CRED_NAME" -o none --parameters "$CRED_JSON"
  echo "Updated the GitHub trust to subject $SUBJECT"
fi

if [ -z "$(az role assignment list --assignee "$SP_ID" --role "$ROLE" --scope "$SCOPE" --query '[0].id' -o tsv)" ]; then
  for attempt in 1 2 3 4 5 6; do  # a new service principal can take a minute to appear
    if az role assignment create --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal \
        --role "$ROLE" --scope "$SCOPE" -o none 2>/dev/null; then
      break
    fi
    [ "$attempt" = 6 ] && { echo "Could not assign the role yet; re-run this script in a minute."; exit 1; }
    sleep 10
  done
  echo "Granted '$ROLE' on resource group $RESOURCE_GROUP only"
fi

echo
if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
  gh secret set AZURE_CLIENT_ID --repo "$REPO" --body "$APP_ID"
  gh secret set AZURE_TENANT_ID --repo "$REPO" --body "$TENANT_ID"
  gh secret set AZURE_SUBSCRIPTION_ID --repo "$REPO" --body "$SUBSCRIPTION_ID"
  echo "Saved the three IDs as repository secrets on $REPO. Setup is complete."
else
  echo "Last step: add these three repository secrets at"
  echo "  https://github.com/$REPO/settings/secrets/actions   (New repository secret)"
  echo
  echo "  AZURE_CLIENT_ID        $APP_ID"
  echo "  AZURE_TENANT_ID        $TENANT_ID"
  echo "  AZURE_SUBSCRIPTION_ID  $SUBSCRIPTION_ID"
fi
