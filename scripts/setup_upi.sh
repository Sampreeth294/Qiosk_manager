#!/usr/bin/env bash
# Use the restaurant's own UPI ID for kiosk payments (no gateway account).
# The kiosk shows a UPI QR with the exact amount; staff confirm the payment
# with "Mark payment received" on the Orders page and the kiosk updates.
# Usage: scripts/setup_upi.sh        (A1 stack, repo root)
#        scripts/setup_upi.sh a2     (A2 stack, a2/ folder)
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "a2" ]; then cd a2; fi
echo "Configuring direct UPI for the stack in: $(pwd)"
[ -f .env ] || { echo ".env not found in $(pwd)"; exit 1; }

echo "Your UPI ID is shown under your QR in GPay/PhonePe/Paytm (e.g. name@okaxis)."
read -r -p "UPI ID: " VPA
read -r -p "Name customers should see [RVCE Canteen]: " PNAME
VPA=${VPA// /}; PNAME=${PNAME:-RVCE Canteen}
[[ "$VPA" =~ ^[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9.-]{1,64}$ ]] || { echo "That does not look like a UPI ID."; exit 1; }
PNAME=$(printf '%s' "$PNAME" | tr -cd 'A-Za-z0-9 .&-' | cut -c1-50)

cp -p .env ".env.bak-$(date +%Y%m%d%H%M%S)"
sed -i -E '/^(PAYMENT_GATEWAY|UPI_VPA|UPI_NAME)=/d' .env
{ echo "PAYMENT_GATEWAY=upi"; echo "UPI_VPA=$VPA"; echo "UPI_NAME=$PNAME"; } >> .env
chmod 600 .env
echo "Saved to .env (backup kept)."
docker compose up -d backend worker
echo "Kiosk UPI QR now pays $VPA ($PNAME). Confirm payments on the Orders page: Mark payment received."
