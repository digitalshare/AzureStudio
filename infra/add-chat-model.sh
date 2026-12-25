#!/usr/bin/env bash
# Deploys a small chat model for "Draft shot list" and turns the feature on.
#
#   Prerequisite: `az login` (the same account that ran infra/setup.sh), and its .env.
#   Usage:        ./infra/add-chat-model.sh
#   Options (environment variables):
#     RESOURCE_GROUP  (default: azurestudio-rg)
#     RESOURCE_NAME   AI resource (default: taken from AZURE_OPENAI_ENDPOINT in .env)
#     VM_NAME         (default: azurestudio-vm)
#     CHAT_MODELS     models to try, best first (default below)
#
# It writes AZURE_CHAT_DEPLOYMENT to .env and, if the VM is running, to the VM's
# settings, then restarts the studio there. Safe to re-run.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"
RESOURCE_GROUP="${RESOURCE_GROUP:-azurestudio-rg}"
VM_NAME="${VM_NAME:-azurestudio-vm}"
read -r -a CHAT_MODELS <<<"${CHAT_MODELS:-gpt-5.4-mini gpt-5-mini gpt-4.1-mini gpt-4o-mini}"

command -v az >/dev/null || { echo "Azure CLI not found. Install it from https://aka.ms/azure-cli"; exit 1; }
az account show >/dev/null 2>&1 || { echo "Not signed in. Run: az login"; exit 1; }
[ -f "$ENV_FILE" ] || { echo "No .env found. Run infra/setup.sh first."; exit 1; }
if [ -z "${RESOURCE_NAME:-}" ]; then
  RESOURCE_NAME="$(sed -n 's|^AZURE_OPENAI_ENDPOINT=https://\([^.]*\)\..*|\1|p' "$ENV_FILE")"
  [ -n "$RESOURCE_NAME" ] || { echo "Could not read the resource name from .env; set RESOURCE_NAME."; exit 1; }
fi
echo "Resource: $RESOURCE_NAME ($RESOURCE_GROUP)"

ERR="$(mktemp)"; trap 'rm -f "$ERR"' EXIT
CHOSEN=""
for model in "${CHAT_MODELS[@]}"; do
  if az cognitiveservices account deployment show -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" \
      --deployment-name "$model" >/dev/null 2>&1; then
    echo "  $model: already deployed"; CHOSEN="$model"; break
  fi
  version="$(az cognitiveservices account list-models -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" -o tsv \
    --query "[?name=='$model' && format=='OpenAI' && lifecycleStatus!='Deprecated'] | [-1].version" 2>/dev/null || true)"
  if [ -z "$version" ] || [ "$version" = "None" ]; then
    echo "  $model: not offered here"; continue
  fi
  first=""
  for sku in GlobalStandard DataZoneStandard Standard; do
    # Capacity is in thousands of tokens a minute; 20 is plenty for drafting.
    if az cognitiveservices account deployment create -g "$RESOURCE_GROUP" -n "$RESOURCE_NAME" \
        --deployment-name "$model" --model-name "$model" --model-version "$version" \
        --model-format OpenAI --sku-name "$sku" --sku-capacity 20 >/dev/null 2>"$ERR"; then
      echo "  $model ($version, $sku): deployed"; CHOSEN="$model"; break 2
    fi
    [ -n "$first" ] || first="$(grep -m1 -E 'ERROR|Message' "$ERR" | cut -c1-240)"
  done
  echo "  $model: could not deploy -- $first"
done
[ -n "$CHOSEN" ] || { echo "No chat model could be deployed (often a quota of 0 on trial subscriptions)."; exit 1; }

# Local settings
if grep -q '^AZURE_CHAT_DEPLOYMENT=' "$ENV_FILE"; then
  sed -i.tmp "s|^AZURE_CHAT_DEPLOYMENT=.*|AZURE_CHAT_DEPLOYMENT=$CHOSEN|" "$ENV_FILE" && rm -f "$ENV_FILE.tmp"
else
  echo "AZURE_CHAT_DEPLOYMENT=$CHOSEN" >>"$ENV_FILE"
fi
echo "Wrote AZURE_CHAT_DEPLOYMENT=$CHOSEN to .env"

# The VM's settings
POWER="$(az vm get-instance-view -g "$RESOURCE_GROUP" -n "$VM_NAME" -o tsv \
  --query "instanceView.statuses[?starts_with(code, 'PowerState/')].displayStatus | [0]" 2>/dev/null || true)"
if [ "$POWER" != "VM running" ]; then
  echo "The VM is ${POWER:-not found}. When it is running, re-run this script to switch the feature on there."
  exit 0
fi
OUT="$(az vm run-command invoke -g "$RESOURCE_GROUP" -n "$VM_NAME" --command-id RunShellScript -o tsv \
  --query "value[0].message" --scripts "
f=/opt/azurestudio/.env
if grep -q '^AZURE_CHAT_DEPLOYMENT=' \$f; then sed -i 's|^AZURE_CHAT_DEPLOYMENT=.*|AZURE_CHAT_DEPLOYMENT=$CHOSEN|' \$f; else echo 'AZURE_CHAT_DEPLOYMENT=$CHOSEN' >>\$f; fi
systemctl restart azurestudio && sleep 3 && systemctl is-active azurestudio && echo CHAT_CHECK=ok")"
if grep -q CHAT_CHECK=ok <<<"$OUT"; then
  echo "The VM now uses $CHOSEN. Open the Sequences tab to draft a shot list."
else
  echo "Updating the VM failed:"; echo "$OUT" | tail -20; exit 1
fi
