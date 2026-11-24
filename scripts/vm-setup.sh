#!/usr/bin/env bash
# Ubuntu 22.04/24.04 (VM or WSL2): installs everything SentinelOps needs. Safe to re-run.
set -euo pipefail

sudo apt-get update -y
sudo apt-get install -y git make python3-venv unzip zip curl gh ca-certificates

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo usermod -aG docker "$USER" || true

# Elasticsearch requirement (persists across reboots)
echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-elastic.conf >/dev/null
sudo sysctl --system >/dev/null

if ! command -v opencode >/dev/null; then
  curl -fsSL https://opencode.ai/install | bash || echo "opencode install failed: see https://opencode.ai"
fi

echo
echo "✔ docker:   $(docker --version 2>/dev/null || echo 'log out/in to use docker without sudo')"
echo "✔ max_map_count: $(sysctl -n vm.max_map_count)  (must be 262144)"
echo "✔ RAM: $(free -g | awk '/Mem/{print $2}') GB  (need >= 8 GB in a VM)"
echo "Next: log out and back in (docker group), then:  make setup && make up"
