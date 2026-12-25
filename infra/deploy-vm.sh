#!/usr/bin/env bash
# Deploys (or updates) AzureStudio on a small Azure VM with HTTPS and a password.
#
#   Prerequisites: `az login`, and a .env created by infra/setup.sh.
#   Usage:         ./infra/deploy-vm.sh            first deploy, or to change settings
#                  ./infra/deploy-vm.sh --update   push new code only; needs no .env and
#                                                  keeps the settings already on the VM
#   Options (environment variables):
#     VM_LOCATION     region for the VM            (default: northcentralus)
#     VM_SIZE         VM size                      (default: Standard_B2ats_v2)
#     RESOURCE_GROUP  resource group               (default: azurestudio-rg)
#     VM_NAME         VM name                      (default: azurestudio-vm)
#     DNS_LABEL       first part of the web address (default: the AI resource name)
#     STUDIO_DOMAIN   your own domain, e.g. studio.example.com (optional; can also
#                     be set in .env). Point its DNS A record at the VM first.
#
# Re-run it any time to push the current code. No SSH port is opened: the script
# installs everything through Azure's run-command channel. Only ports 80 and 443
# are reachable, and Caddy gets a Let's Encrypt certificate automatically.
# If STUDIO_PASSWORD is not set in .env, a random one is generated and saved there.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"
MODE=full; [ "${1:-}" = "--update" ] && MODE=update
get() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- || true; }

VM_LOCATION="${VM_LOCATION:-northcentralus}"
VM_SIZE="${VM_SIZE:-Standard_B2ats_v2}"
RESOURCE_GROUP="${RESOURCE_GROUP:-azurestudio-rg}"
VM_NAME="${VM_NAME:-azurestudio-vm}"
SITES=""; ENV_B64=""

if [ "$MODE" = full ]; then
  [ -f "$ENV_FILE" ] || { echo "No .env found. Run infra/setup.sh first, or use --update to push code only."; exit 1; }
  ENDPOINT="$(get AZURE_OPENAI_ENDPOINT)"
  DNS_LABEL="${DNS_LABEL:-$(echo "$ENDPOINT" | sed -E 's#https://([^.]+)\..*#\1#')}"
  HOST="$DNS_LABEL.$VM_LOCATION.cloudapp.azure.com"
  STUDIO_DOMAIN="${STUDIO_DOMAIN:-$(get STUDIO_DOMAIN)}"
  SITES="$HOST${STUDIO_DOMAIN:+, $STUDIO_DOMAIN}"
  if [ -z "$(get STUDIO_PASSWORD)" ]; then
    printf '\nSTUDIO_PASSWORD=%s\n' "$(python3 -c 'import secrets,string; print("".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(20)))')" >>"$ENV_FILE"
    echo "Generated a studio password and saved it in .env (STUDIO_PASSWORD)."
  fi
fi

command -v az >/dev/null || { echo "Azure CLI not found."; exit 1; }
[ -n "${DRY_RUN:-}" ] || az account show >/dev/null 2>&1 || { echo "Not signed in. Run: az login"; exit 1; }

if [ -n "${DRY_RUN:-}" ]; then
  :
elif ! VM_ERROR="$(az vm show -g "$RESOURCE_GROUP" -n "$VM_NAME" -o none 2>&1)"; then
  if ! echo "$VM_ERROR" | grep -q -E 'ResourceNotFound|ResourceGroupNotFound'; then
    echo "Could not look up the VM in subscription '$(az account show --query name -o tsv)':"
    echo "$VM_ERROR" | grep -v -i warning | head -5
    exit 1
  fi
  if [ "$MODE" = update ]; then
    echo "VM $VM_NAME was not found in resource group $RESOURCE_GROUP of subscription '$(az account show --query name -o tsv)'."
    echo "If the studio is in another subscription, select it with: az account set --subscription <name or id>"
    exit 1
  fi
  echo "Creating VM $VM_NAME ($VM_SIZE, $VM_LOCATION)"
  az vm create -g "$RESOURCE_GROUP" -n "$VM_NAME" --location "$VM_LOCATION" \
    --image Ubuntu2404 --size "$VM_SIZE" \
    --admin-username azureuser --generate-ssh-keys \
    --os-disk-size-gb 64 --storage-sku Premium_LRS \
    --public-ip-sku Standard --public-ip-address-dns-name "$DNS_LABEL" \
    --nsg-rule NONE -o none
  az vm open-port -g "$RESOURCE_GROUP" -n "$VM_NAME" --port 80,443 --priority 900 -o none
fi

REMOTE="$(mktemp)"; trap 'rm -f "$REMOTE"' EXIT
VERSION="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
CODE_B64="$(cd "$ROOT" && COPYFILE_DISABLE=1 tar czf - --no-xattrs --exclude=__pycache__ app previs requirements.txt | base64 -w0)"
[ "$MODE" = full ] && ENV_B64="$(cat <<ENV | base64 -w0
AZURE_OPENAI_ENDPOINT=$ENDPOINT
AZURE_OPENAI_API_KEY=$(get AZURE_OPENAI_API_KEY)
AZURE_IMAGE_DEPLOYMENT=$(get AZURE_IMAGE_DEPLOYMENT)
AZURE_IMAGE_API_VERSION=$(get AZURE_IMAGE_API_VERSION)
AZURE_IMAGE_QUALITY=$(get AZURE_IMAGE_QUALITY)
AZURE_SORA_DEPLOYMENT=$(get AZURE_SORA_DEPLOYMENT)
AZURE_SORA_API_STYLE=$(get AZURE_SORA_API_STYLE)
DAILY_CLIP_LIMIT=$(get DAILY_CLIP_LIMIT)
STUDIO_PASSWORD=$(get STUDIO_PASSWORD)
MAX_CONCURRENT_CLIPS=1
BLENDER_PYTHON=/opt/azurestudio/.bvenv/bin/python
DATA_DIR=/var/lib/azurestudio
ENV
)"

cat >"$REMOTE" <<REMOTE_SCRIPT
set -e
export DEBIAN_FRONTEND=noninteractive
if ! command -v caddy >/dev/null || ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
  apt-get update -qq
  apt-get install -y -qq python3-venv caddy >/dev/null
fi
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi
id azurestudio >/dev/null 2>&1 || useradd --system --home /opt/azurestudio --shell /usr/sbin/nologin azurestudio
mkdir -p /opt/azurestudio /var/lib/azurestudio
rm -rf /opt/azurestudio/app /opt/azurestudio/previs
echo '$CODE_B64' | base64 -d | tar xzf - -C /opt/azurestudio
echo '$VERSION' >/opt/azurestudio/VERSION
[ -d /opt/azurestudio/.venv ] || python3 -m venv /opt/azurestudio/.venv
/opt/azurestudio/.venv/bin/pip install -q -r /opt/azurestudio/requirements.txt
# Blender (for the Sequences page) needs Python 3.13 and a few X/GL libraries.
if ! /opt/azurestudio/.bvenv/bin/python -c 'import bpy' 2>/dev/null; then
  apt-get update -qq
  apt-get install -y -qq libx11-6 libxrender1 libxfixes3 libxi6 libxkbcommon0 libsm6 libice6 libxext6 libgl1 libegl1 >/dev/null
  /opt/azurestudio/.venv/bin/pip install -q uv
  export UV_PYTHON_INSTALL_DIR=/opt/azurestudio/.python UV_CACHE_DIR=/tmp/uv-cache
  rm -rf /opt/azurestudio/.bvenv
  /opt/azurestudio/.venv/bin/uv venv -q --python 3.13 /opt/azurestudio/.bvenv
  /opt/azurestudio/.venv/bin/uv pip install -q --python /opt/azurestudio/.bvenv/bin/python bpy
  rm -rf /tmp/uv-cache
fi
if [ -n '$ENV_B64' ]; then
  echo '$ENV_B64' | base64 -d >/opt/azurestudio/.env
fi
grep -q '^BLENDER_PYTHON=' /opt/azurestudio/.env || echo 'BLENDER_PYTHON=/opt/azurestudio/.bvenv/bin/python' >>/opt/azurestudio/.env
chmod 600 /opt/azurestudio/.env
chown -R azurestudio:azurestudio /opt/azurestudio/.env /var/lib/azurestudio
cat >/etc/systemd/system/azurestudio.service <<UNIT
[Unit]
Description=AzureStudio
After=network-online.target
Wants=network-online.target

[Service]
User=azurestudio
WorkingDirectory=/opt/azurestudio
Environment=HOME=/var/lib/azurestudio
ExecStart=/opt/azurestudio/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
if [ -n '$SITES' ]; then
cat >/etc/caddy/Caddyfile <<CADDY
$SITES {
	encode gzip
	reverse_proxy 127.0.0.1:8000
}
CADDY
fi
systemctl daemon-reload
systemctl enable -q azurestudio caddy
systemctl restart azurestudio
systemctl reload caddy 2>/dev/null || systemctl restart caddy
sleep 4
echo "version: $VERSION"
echo "service: \$(systemctl is-active azurestudio)  caddy: \$(systemctl is-active caddy)"
echo "local check: \$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/session)"
echo "blender: \$(sudo -u azurestudio HOME=/var/lib/azurestudio /opt/azurestudio/.bvenv/bin/python -c 'import bpy; print(bpy.app.version_string)' 2>&1 | tail -1)"
free -m | sed -n 2,3p; df -h / | tail -1
if systemctl is-active --quiet azurestudio && [ "\$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/session)" = 200 ]; then
  echo "DEPLOY_CHECK=ok"
else
  echo "DEPLOY_CHECK=failed"
  journalctl -u azurestudio -n 20 --no-pager
fi
REMOTE_SCRIPT

if [ -n "${DRY_RUN:-}" ]; then cat "$REMOTE"; exit 0; fi
POWER="$(az vm get-instance-view -g "$RESOURCE_GROUP" -n "$VM_NAME" \
  --query "instanceView.statuses[?starts_with(code, 'PowerState/')].displayStatus | [0]" -o tsv)"
if [ "$POWER" != "VM running" ]; then
  echo "The VM is not running (state: ${POWER:-unknown}), so there is nothing to deploy to."
  echo "Start it, then deploy again:  az vm start -g $RESOURCE_GROUP -n $VM_NAME"
  exit 3  # distinct code: the CI workflow reports a stopped VM as a warning, not a failure
fi
echo "Installing the studio on the VM (10-15 minutes when Blender is installed for the first time)"
OUTPUT="$(az vm run-command invoke -g "$RESOURCE_GROUP" -n "$VM_NAME" --command-id RunShellScript \
  --scripts @"$REMOTE" --query "value[0].message" -o tsv)"
echo "$OUTPUT"
if ! echo "$OUTPUT" | grep -q 'DEPLOY_CHECK=ok'; then
  echo "The studio did not come back up after the deploy; see the output above."
  exit 1
fi

echo
if [ "$MODE" = full ]; then
  echo "Studio address: https://${STUDIO_DOMAIN:-$HOST}"
  echo "Password:       the STUDIO_PASSWORD line in .env"
else
  echo "Code updated; address, password and Azure settings on the VM are unchanged."
fi
