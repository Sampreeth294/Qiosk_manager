#!/usr/bin/env bash
# Store Razorpay API keys for online UPI payment at the kiosk.
# Asks for Key Id and Key Secret (hidden), writes them to .env (backup kept),
# restarts backend + worker and checks the keys against Razorpay.
# Usage: scripts/setup_razorpay.sh        (A1 stack, repo root)
#        scripts/setup_razorpay.sh a2     (A2 stack, a2/ folder)
# Keys: Razorpay Dashboard -> Account & Settings -> API Keys -> Generate.
#   rzp_test_...  = test mode (no real money)   rzp_live_... = real money
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "a2" ]; then cd a2; fi
echo "Configuring Razorpay for the stack in: $(pwd)"
[ -f .env ] || { echo ".env not found in $(pwd)"; exit 1; }

read -r -p "Razorpay Key Id (rzp_test_... or rzp_live_...): " KEY_ID
read -r -s -p "Razorpay Key Secret (hidden): " KEY_SECRET; echo
KEY_ID=${KEY_ID// /}; KEY_SECRET=${KEY_SECRET// /}
case "$KEY_ID" in rzp_test_*|rzp_live_*) ;; *) echo "Key Id must start with rzp_test_ or rzp_live_."; exit 1;; esac
[ -n "$KEY_SECRET" ] || { echo "Key Secret is empty."; exit 1; }

# Check the keys before saving them (lists at most 1 payment link).
code=$(curl -s -o /dev/null -w '%{http_code}' -u "$KEY_ID:$KEY_SECRET" "https://api.razorpay.com/v1/payment_links?count=1" || true)
if [ "$code" != "200" ]; then
  echo "Razorpay rejected these keys or is unreachable (HTTP $code). Nothing was changed."
  exit 1
fi
echo "Keys accepted by Razorpay."

cp -p .env ".env.bak-$(date +%Y%m%d%H%M%S)"
sed -i -E '/^(PAYMENT_GATEWAY|RAZORPAY_KEY_ID|RAZORPAY_KEY_SECRET)=/d' .env
{ echo "PAYMENT_GATEWAY=razorpay"; echo "RAZORPAY_KEY_ID=$KEY_ID"; echo "RAZORPAY_KEY_SECRET=$KEY_SECRET"; } >> .env
chmod 600 .env
echo "Saved to .env (backup kept)."

docker compose up -d backend worker
case "$KEY_ID" in
  rzp_test_*) echo "TEST MODE: on the payment page choose UPI and enter success@razorpay (no real money).";;
  rzp_live_*) echo "LIVE MODE: payments are real money.";;
esac
