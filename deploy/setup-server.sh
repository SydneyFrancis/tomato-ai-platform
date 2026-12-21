#!/usr/bin/env bash
# Run this on a fresh Oracle Cloud ARM Ubuntu instance.
# Usage: bash setup-server.sh <DUCKDNS_SUBDOMAIN> <DUCKDNS_TOKEN>
set -euo pipefail

SUBDOMAIN="${1:?Usage: setup-server.sh <duckdns-subdomain> <duckdns-token>}"
TOKEN="${2:?Usage: setup-server.sh <duckdns-subdomain> <duckdns-token>}"
DOMAIN="${SUBDOMAIN}.duckdns.org"

echo "==> Updating system"
sudo apt-get update -qq && sudo apt-get upgrade -y -qq

echo "==> Installing Docker"
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"

echo "==> Installing Docker Compose plugin"
sudo apt-get install -y -qq docker-compose-plugin

echo "==> Setting up DuckDNS"
mkdir -p ~/duckdns
cat > ~/duckdns/duck.sh <<DUCKEOF
#!/bin/bash
echo url="https://www.duckdns.org/update?domains=${SUBDOMAIN}&token=${TOKEN}&ip=" | curl -k -o ~/duckdns/duck.log -K -
DUCKEOF
chmod +x ~/duckdns/duck.sh
~/duckdns/duck.sh
(crontab -l 2>/dev/null; echo "*/5 * * * * ~/duckdns/duck.sh >/dev/null 2>&1") | crontab -

echo "==> Opening firewall ports"
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save

echo "==> Cloning repo"
cd ~
git clone https://github.com/SydneyFrancis/tomato-ai-platform.git
cd tomato-ai-platform/deploy

echo "==> Creating .env"
INTERNAL_TOKEN=$(openssl rand -hex 24)
cat > .env <<ENVEOF
INTERNAL_TOKEN=${INTERNAL_TOKEN}
DOMAIN=${DOMAIN}
ENVEOF

echo "==> Building and starting"
sudo docker compose -f docker-compose.prod.yml up -d --build

echo ""
echo "==> Done!"
echo "    Domain: https://${DOMAIN}"
echo "    Test:   curl https://${DOMAIN}/healthz"
echo ""
echo "    NOTE: Caddy needs a minute to get the TLS certificate."
echo "    If curl fails, wait 60s and try again."
