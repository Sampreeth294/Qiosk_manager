#!/usr/bin/env bash
# demo-stop.sh: stop the on-demand services (Coder, its workspaces, Portainer)
# to free RAM. Theia, kiosk-hub and qiosk-a1 stay on.
#
#   ./scripts/demo-stop.sh
#
# Uses sudo for exactly one command: `systemctl stop coder`.
# Stops only containers labelled as Coder workspaces and the "portainer" container.
set -uo pipefail

echo "Free RAM before: $(free -m | awk '/^Mem:/{print $7}') MB"

ws=$(docker ps -q --filter label=coder.workspace)
if [ -n "$ws" ]; then
  echo "== stopping Coder workspace containers"
  docker stop $ws > /dev/null && echo "  stopped: $(echo $ws | wc -w)"
fi

echo "== Portainer"
docker stop portainer > /dev/null 2>&1 && echo "  stopped" || echo "  was not running"

echo "== Coder (sudo needed)"
sudo systemctl stop coder && echo "  stopped"

sleep 2
echo "Free RAM after: $(free -m | awk '/^Mem:/{print $7}') MB"
