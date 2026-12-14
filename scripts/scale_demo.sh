#!/usr/bin/env bash
# scale_demo.sh: "rapid elasticity" demo. Scale the qiosk-a1 sync worker out
# to 2 containers and back in to 1. Two workers are safe: each operation is
# claimed with an atomic lease, so no operation is ever sent twice.
#
#   ./scripts/scale_demo.sh up     # 1 -> 2 workers
#   ./scripts/scale_demo.sh down   # 2 -> 1 worker
#   ./scripts/scale_demo.sh        # show the current count
#
# No sudo. Only the qiosk-a1 "worker" service changes; nothing is recreated.
set -euo pipefail
cd "$(dirname "$0")/.."

show() {
  echo "workers running: $(docker compose ps -q worker | wc -l)"
  docker compose ps worker --format 'table {{.Name}}\t{{.Status}}'
  docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}' \
    $(docker compose ps -q worker)
}

case "${1:-show}" in
  up)   echo "Scaling OUT: 1 -> 2 workers";  docker compose up -d --no-recreate --scale worker=2 worker ;;
  down) echo "Scaling IN: 2 -> 1 worker";    docker compose up -d --no-recreate --scale worker=1 worker ;;
  show) ;;
  *)    echo "usage: $0 [up|down]"; exit 1 ;;
esac
sleep 3
show
echo "Free RAM: $(free -m | awk '/^Mem:/{print $7}') MB   (watch it in the Cloud Console: http://$(tailscale ip -4 | head -1):8000/console)"
