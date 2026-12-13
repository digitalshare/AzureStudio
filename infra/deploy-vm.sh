#!/usr/bin/env bash
# Deploys (or updates) AzureStudio on a small Azure VM with HTTPS and a password.
#
#   Prerequisites: `az login`, and a .env created by infra/setup.sh.
#   Usage:         ./infra/deploy-vm.sh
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
[ -f "$ENV_FILE" ] || { echo "No .env found. Run infra/setup.sh first."; exit 1; }
get() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- || true; }

VM_LOCATION="${VM_LOCATION:-northcentralus}"
VM_SIZE="${VM_SIZE:-Standard_B2ats_v2}"
RESOURCE_GROUP="${RESOURCE_GROUP:-azurestudio-rg}"
VM_NAME="${VM_NAME:-azurestudio-vm}"
ENDPOINT="$(get AZURE_OPENAI_ENDPOINT)"
DNS_LABEL="${DNS_LABEL:-$(echo "$ENDPOINT" | sed -E 's#https://([^.]+)\..*#\1#')}"
HOST="$DNS_LABEL.$VM_LOCATION.cloudapp.azure.com"
STUDIO_DOMAIN="${STUDIO_DOMAIN:-$(get STUDIO_DOMAIN)}"
SITES="$HOST${STUDIO_DOMAIN:+, $STUDIO_DOMAIN}"

if [ -z "$(get STUDIO_PASSWORD)" ]; then
  printf '\nSTUDIO_PASSWORD=%s\n' "$(python3 -c 'import secrets,string; print("".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(20)))')" >>"$ENV_FILE"
  echo "Generated a studio password and saved it in .env (STUDIO_PASSWORD)."
fi

command -v az >/dev/null || { echo "Azure CLI not found."; exit 1; }
az account show >/dev/null 2>&1 || { echo "Not signed in. Run: az login"; exit 1; }

if ! az vm show -g "$RESOURCE_GROUP" -n "$VM_NAME" >/dev/null 2>&1; then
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
CODE_B64="$(cd "$ROOT" && tar czf - --exclude=__pycache__ app requirements.txt | base64 -w0)"
ENV_B64="$(cat <<ENV | base64 -w0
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
rm -rf /opt/azurestudio/app
echo '$CODE_B64' | base64 -d | tar xzf - -C /opt/azurestudio
[ -d /opt/azurestudio/.venv ] || python3 -m venv /opt/azurestudio/.venv
/opt/azurestudio/.venv/bin/pip install -q -r /opt/azurestudio/requirements.txt
echo '$ENV_B64' | base64 -d >/opt/azurestudio/.env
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
ExecStart=/opt/azurestudio/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/caddy/Caddyfile <<CADDY
$SITES {
	encode gzip
	reverse_proxy 127.0.0.1:8000
}
CADDY
systemctl daemon-reload
systemctl enable -q azurestudio caddy
systemctl restart azurestudio
systemctl reload caddy 2>/dev/null || systemctl restart caddy
sleep 4
echo "service: \$(systemctl is-active azurestudio)  caddy: \$(systemctl is-active caddy)"
echo "local check: \$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/session)"
REMOTE_SCRIPT

echo "Installing the studio on the VM (a few minutes the first time)"
az vm run-command invoke -g "$RESOURCE_GROUP" -n "$VM_NAME" --command-id RunShellScript \
  --scripts @"$REMOTE" --query "value[0].message" -o tsv

echo
echo "Studio address: https://${STUDIO_DOMAIN:-$HOST}"
echo "Password:       the STUDIO_PASSWORD line in .env"
