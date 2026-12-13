#!/usr/bin/env bash
# Creates the Azure resources AzureStudio needs and writes .env.
#
#   Prerequisite: Azure CLI (https://aka.ms/azure-cli), then `az login`.
#   Usage:        ./infra/setup.sh
#   Options (environment variables):
#     LOCATION        Azure region            (default: eastus2)
#     RESOURCE_GROUP  resource group name     (default: azurestudio-rg)
#     RESOURCE_NAME   AI resource name        (default: azurestudio-<random>)
#
# Safe to re-run with the same RESOURCE_NAME. To remove everything afterwards:
#   az group delete --name azurestudio-rg
set -euo pipefail

LOCATION="${LOCATION:-eastus2}"
RESOURCE_GROUP="${RESOURCE_GROUP:-azurestudio-rg}"
RESOURCE_NAME="${RESOURCE_NAME:-azurestudio-$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')}"
ENV_FILE="$(cd "$(dirname "$0")/.." && pwd)/.env"

# Models to try, best first. The first one of each list that deploys is used.
IMAGE_MODELS=(FLUX.2-pro FLUX-1.1-pro gpt-image-1.5 gpt-image-1-mini)
VIDEO_MODELS=(sora-2)

command -v az >/dev/null || { echo "Azure CLI not found. Install it from https://aka.ms/azure-cli"; exit 1; }
az account show >/dev/null 2>&1 || { echo "Not signed in. Run: az login"; exit 1; }
echo "Subscription: $(az account show --query name -o tsv)"
echo "Creating $RESOURCE_NAME in $RESOURCE_GROUP ($LOCATION)"

az provider register --namespace Microsoft.CognitiveServices --wait >/dev/null
az group create --name "$RESOURCE_GROUP" --location "$LOCATION" >/dev/null

if ! az cognitiveservices account show -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" >/dev/null 2>&1; then
  az cognitiveservices account create \
    --resource-group "$RESOURCE_GROUP" --name "$RESOURCE_NAME" --location "$LOCATION" \
    --kind AIServices --sku S0 --custom-domain "$RESOURCE_NAME" --yes >/dev/null
fi

# deploy <model>: deploys under the model's own name; returns non-zero if it cannot.
deploy() {
  local model="$1" version format sku first=""
  IFS=$'\t' read -r version format < <(az cognitiveservices account list-models \
    -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" -o tsv 2>/dev/null \
    --query "[?name=='$model' && lifecycleStatus!='Deprecated'] | [0].{v:version,f:format}") || true
  if [ -z "${version:-}" ] || [ "$version" = "None" ]; then
    echo "  $model: not offered (or retired) in $LOCATION for this subscription"
    return 1
  fi
  for sku in GlobalStandard Standard; do
    if az cognitiveservices account deployment create \
        -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" --deployment-name "$model" \
        --model-name "$model" --model-version "$version" --model-format "$format" \
        --sku-name "$sku" --sku-capacity 1 >/dev/null 2>"$ERR"; then
      echo "  $model ($version, $sku): deployed"
      return 0
    fi
    [ -n "$first" ] || first="$(grep -m1 -E 'ERROR|Message' "$ERR" | cut -c1-240)"
  done
  echo "  $model: could not deploy -- $first"
  return 1
}

ERR="$(mktemp)"; trap 'rm -f "$ERR"' EXIT
IMAGE_DEPLOYMENT=""; SORA_DEPLOYMENT=""
echo "Image model:"
for m in "${IMAGE_MODELS[@]}"; do if deploy "$m"; then IMAGE_DEPLOYMENT="$m"; break; fi; done
echo "Video model:"
for m in "${VIDEO_MODELS[@]}"; do if deploy "$m"; then SORA_DEPLOYMENT="$m"; break; fi; done

ENDPOINT="https://${RESOURCE_NAME}.cognitiveservices.azure.com"
KEY="$(az cognitiveservices account keys list -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" --query key1 -o tsv)"

[ -f "$ENV_FILE" ] && cp "$ENV_FILE" "$ENV_FILE.bak"
umask 077
cat >"$ENV_FILE" <<ENV
AZURE_OPENAI_ENDPOINT=$ENDPOINT
AZURE_OPENAI_API_KEY=$KEY
AZURE_IMAGE_DEPLOYMENT=$IMAGE_DEPLOYMENT
AZURE_IMAGE_API_VERSION=2025-04-01-preview
AZURE_IMAGE_QUALITY=medium
AZURE_SORA_DEPLOYMENT=$SORA_DEPLOYMENT
AZURE_SORA_API_STYLE=auto
DAILY_CLIP_LIMIT=20
DATA_DIR=data
ENV

echo
echo "Wrote $ENV_FILE"
echo "  Animated image mode: ${IMAGE_DEPLOYMENT:-NOT AVAILABLE}"
echo "  Sora video mode:     ${SORA_DEPLOYMENT:-NOT AVAILABLE}"
if [ -z "$IMAGE_DEPLOYMENT$SORA_DEPLOYMENT" ]; then
  echo "No model could be deployed. See 'If a model will not deploy' in README.md."
  exit 1
fi
echo "Start the studio with:  uvicorn app.main:app --port 8000"
