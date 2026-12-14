#!/usr/bin/env bash
# demo-start.sh: start the on-demand private-cloud services for a demo and print
# every URL. Coder and Portainer are kept off normally to save RAM.
#
#   ./scripts/demo-start.sh
#
# Uses sudo for exactly one command: `systemctl start coder`.
# Touches only: coder.service, the "portainer" and "theia" containers and the
# qiosk-a1 "edge" container. Never kubeshield, maritime or secdemo.
set -uo pipefail
cd "$(dirname "$0")/.."

TS_IP=$(tailscale ip -4 2>/dev/null | head -1)
[ -n "$TS_IP" ] || { echo "Tailscale is not up (run: sudo tailscale up)"; exit 1; }

wait_tcp() {  # host port name [seconds]
  for _ in $(seq 1 "${4:-60}"); do
    if (echo > "/dev/tcp/$1/$2") 2>/dev/null; then echo "  ✅ $3 is up"; return 0; fi
    sleep 1
  done
  echo "  ❌ $3 did not come up on $1:$2"; return 1
}

echo "Free RAM before: $(free -m | awk '/^Mem:/{print $7}') MB"

echo "== Theia (always on)"
[ "$(docker inspect -f '{{.State.Running}}' theia 2>/dev/null)" = true ] || docker start theia > /dev/null
wait_tcp "$TS_IP" 3100 "Theia"

echo "== edge (HTTPS for A2; re-created if it missed the Tailscale IP at boot)"
docker compose up -d edge > /dev/null 2>&1
wait_tcp "$TS_IP" 8445 "edge / Sync API"

echo "== Portainer"
docker start portainer > /dev/null
wait_tcp "$TS_IP" 9443 "Portainer"

echo "== Coder (sudo needed)"
sudo systemctl start coder
wait_tcp 127.0.0.1 3000 "Coder" 90

echo "Free RAM after: $(free -m | awk '/^Mem:/{print $7}') MB"
cat <<EOF

Open from A1 or A2 (Tailscale):
  Cloud Console   http://$TS_IP:8000/console
  kiosk.api docs  http://$TS_IP:8000/docs
  Qiosk UI        https://$TS_IP:8443/
  Sync API health https://$TS_IP:8445/healthz
  Theia IDE       http://$TS_IP:3100/
  Coder           http://$TS_IP:3000/
  Portainer       https://$TS_IP:9443/   (first start: create the admin user within 5 minutes)
  SSH / git       ssh sampreeths@$TS_IP   |   git clone ssh://sampreeths@$TS_IP/home/sampreeths/git/kiosk-project.git
  FTP             ftp $TS_IP   (user kioskftp)

Low on RAM? Optional, NOT run by this script. Pause the unrelated projects for the demo:
  docker stop secdemo-control-plane secdemo-worker kubeshield maritime-mongodb-alt
and start them again afterwards:
  docker start secdemo-control-plane secdemo-worker kubeshield maritime-mongodb-alt
EOF
