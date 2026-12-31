#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]] || { echo "Native x86_64 Linux with KVM is required." >&2; exit 1; }
for device in /dev/kvm /dev/net/tun; do
  [[ -c "$device" ]] || { echo "$device is missing (KVM or TUN unavailable on the host)." >&2; exit 1; }
done
command -v docker >/dev/null || { echo "Docker is not installed." >&2; exit 1; }
docker compose version
docker info --format 'Docker: {{.ServerVersion}} / {{.Architecture}}'
test -f .env || { echo "Copy .env.example to .env and configure FB_SUPERADMIN_TOKEN." >&2; exit 1; }
docker compose config --quiet
echo "Basic host checks passed. Run python3 scripts/smoke-test.py after deployment to test real VM boot."
