#!/usr/bin/env bash
# One-time setup of the AegisOps toolchain inside WSL2 Ubuntu.
#   bash scripts/wsl/setup-wsl.sh        (run from the AegisOps folder, asks for sudo)
# Installs: Docker Engine + Compose (inside WSL, NOT Docker Desktop: Filebeat must
# read /var/lib/docker/containers), Python venv tooling, kubectl, minikube;
# sets vm.max_map_count for Elasticsearch; creates the Python virtualenvs.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

echo "== systemd"
if [ "$(ps -p 1 -o comm=)" != "systemd" ]; then
  echo "systemd is not PID 1. Enabling it in /etc/wsl.conf. Afterwards run 'wsl --shutdown' in Windows PowerShell, reopen Ubuntu and run this script again."
  printf '[boot]\nsystemd=true\n' | sudo tee /etc/wsl.conf >/dev/null
  exit 1
fi

echo "== packages"
sudo apt-get update -y
sudo apt-get install -y docker.io docker-compose-v2 python3 python3-venv python3-pip curl jq conntrack

echo "== docker"
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"

echo "== Elasticsearch kernel setting"
echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-elasticsearch.conf >/dev/null
sudo sysctl -w vm.max_map_count=262144

echo "== kubectl + minikube"
if ! command -v kubectl >/dev/null; then
  ver=$(curl -fsSL https://dl.k8s.io/release/stable.txt)
  curl -fsSLo /tmp/kubectl "https://dl.k8s.io/release/${ver}/bin/linux/amd64/kubectl"
  sudo install -m 0755 /tmp/kubectl /usr/local/bin/kubectl
fi
if ! command -v minikube >/dev/null; then
  curl -fsSLo /tmp/minikube https://storage.googleapis.com/minikube/releases/latest/minikube-linux-amd64
  sudo install -m 0755 /tmp/minikube /usr/local/bin/minikube
fi

echo "== Python virtualenvs"
for svc in anomaly-detection remediation-engine; do
  (cd "$ROOT/services/$svc" && python3 -m venv venv && venv/bin/pip install -q --upgrade pip \
     && venv/bin/pip install -q -r requirements.txt)
done

echo
echo "Done. Close this Ubuntu window and open a new one (so the docker group applies), then:"
echo "  docker run --rm hello-world"
echo "  cd $ROOT && docker compose -f docker-compose.yml up -d --build"
