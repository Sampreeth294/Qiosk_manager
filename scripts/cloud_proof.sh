#!/usr/bin/env bash
# cloud_proof.sh: show what is stored in the A1 private cloud (read-only, no sudo).
# Run it before and after a change on A2 (e.g. place an order) to show the data
# arriving in A1.
#
#   ./scripts/cloud_proof.sh
#
# Reads only: MongoDB counts (qiosk-a1 mongo), Sync API request log, the
# cloud-media folder and the kiosk hub API. Changes nothing. Prints no secrets.
set -uo pipefail
cd "$(dirname "$0")/.."

hr() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
mongo_eval() { docker compose exec -T mongo mongosh --quiet --eval "$1" 2>/dev/null; }

printf '\033[1mQiosk private cloud (A1) proof - %s\033[0m\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')"
echo "host: $(hostname)   tailscale: $(tailscale ip -4 2>/dev/null | head -1 || echo n/a)"

hr "1. Documents per collection (A1 MongoDB, container qiosk-a1-mongo-1)"
mongo_eval '
for (const name of ["qiosk", "qiosk_cloud"]) {
  const d = db.getSiblingDB(name);
  const rows = d.getCollectionNames().sort().map(c => [c, d.getCollection(c).countDocuments({})]);
  const total = rows.reduce((s, r) => s + r[1], 0);
  print(`-- ${name}: ${rows.length} collections, ${total} documents` +
        (name === "qiosk" ? "  (business data; empty collections hidden)" : "  (Sync API = old Cosmos DB)"));
  rows.filter(r => r[1] > 0 || name === "qiosk_cloud")
      .forEach(r => print("   " + r[0].padEnd(34) + String(r[1]).padStart(7)));
}'

hr "2. Latest 5 sync events stored in the cloud (qiosk_cloud.operations)"
mongo_eval '
const ops = db.getSiblingDB("qiosk_cloud").operations;
print("   seq   received (UTC)        from  event                       entity");
ops.find({void: {$ne: true}}).sort({cloudSequence: -1}).limit(5).forEach(o =>
  print("   " + String(o.cloudSequence).padEnd(5) + " " +
        (o.receivedAt ? o.receivedAt.toISOString().slice(0, 19).replace("T", " ") : "-").padEnd(21) + " " +
        String(o.sourceDeviceId).padEnd(5) + " " + String(o.eventType).padEnd(27) + " " +
        o.entityType + " v" + o.entityVersion));
const ctr = db.getSiblingDB("qiosk_cloud").counters.findOne({_id: "cloudSequence"});
print("   cloud sequence counter: " + (ctr ? ctr.value : 0));'

hr "3. Device cursors (how far each device has read the cloud feed)"
a1=$(mongo_eval 'const s=db.getSiblingDB("qiosk").sync_syncstate.findOne(); print((s&&s.inbound_cursor)||"-", "| last ack:", s&&s.last_ack_at?s.last_ack_at.toISOString().slice(0,19):"-")')
echo "   A1 cursor: $a1"
for dev in A1 A2; do
  line=$(docker compose logs --no-log-prefix --since 24h sync-api 2>/dev/null | grep "/devices/$dev/events?after=" | tail -1)
  cur=$(sed -nE 's/.*events\?after=([0-9]*).*/\1/p' <<< "$line")
  echo "   $dev last request seen by the Sync API: after=${cur:-none in last 24 h}"
done

hr "4. Menu images in the cloud (cloud-media/, the old Azure Blob Storage)"
n=0; bytes=0
for f in cloud-media/*; do
  case "$f" in *.type) continue;; esac
  [ -f "$f" ] || continue
  n=$((n + 1)); bytes=$((bytes + $(stat -c %s "$f")))
done
echo "   $n images, $(numfmt --to=iec --suffix=B "$bytes" 2>/dev/null || echo "$bytes bytes")"

hr "5. Kiosks connected to the kiosk hub (curl localhost:8000/kiosks)"
if out=$(curl -s -m 4 http://localhost:8000/kiosks); then
  python3 - "$out" <<'PY'
import json, sys
try:
    kiosks = json.loads(sys.argv[1])
except ValueError:
    print("   unexpected reply:", sys.argv[1][:200]); sys.exit()
if not kiosks:
    print("   no kiosks registered")
for k in kiosks:
    print("   {:<12} {:<8} ip={:<16} last_seen={}".format(
        str(k.get("kiosk_id") or k.get("_id") or k.get("name")), str(k.get("status", "-")),
        str(k.get("ip", "-")), k.get("last_seen", "-")))
PY
else
  echo "   kiosk hub not reachable on localhost:8000"
fi
echo
