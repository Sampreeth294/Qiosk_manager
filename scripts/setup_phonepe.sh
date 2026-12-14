#!/usr/bin/env bash
# Store PhonePe Payment Gateway credentials for online UPI payment at the kiosk.
# Asks for Client ID, Client Secret (hidden), Client Version and environment,
# checks them against PhonePe, writes them to .env (backup kept) and restarts
# backend + worker.
# Usage: scripts/setup_phonepe.sh        (A1 stack, repo root)
#        scripts/setup_phonepe.sh a2     (A2 stack, a2/ folder)
# Credentials: PhonePe Business Dashboard -> Developer Settings -> API Keys.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "a2" ]; then cd a2; fi
echo "Configuring PhonePe for the stack in: $(pwd)"
[ -f .env ] || { echo ".env not found in $(pwd)"; exit 1; }

read -r -p "PhonePe Client ID: " CLIENT_ID
read -r -s -p "PhonePe Client Secret (hidden): " CLIENT_SECRET; echo
read -r -p "Client Version [1]: " CLIENT_VERSION
read -r -p "Environment: sandbox (test, no real money) or production [sandbox]: " PP_ENV
CLIENT_ID=${CLIENT_ID// /}; CLIENT_SECRET=${CLIENT_SECRET// /}
CLIENT_VERSION=${CLIENT_VERSION:-1}; PP_ENV=${PP_ENV:-sandbox}
case "$PP_ENV" in sandbox|production) ;; *) echo "Environment must be sandbox or production."; exit 1;; esac
[ -n "$CLIENT_ID" ] && [ -n "$CLIENT_SECRET" ] || { echo "Client ID and Secret are required."; exit 1; }

if [ "$PP_ENV" = production ]; then
  TOKEN_URL=https://api.phonepe.com/apis/identity-manager/v1/oauth/token
else
  TOKEN_URL=https://api-preprod.phonepe.com/apis/pg-sandbox/v1/oauth/token
fi
# Check the credentials before saving them (asks PhonePe for an access token).
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$TOKEN_URL" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode "client_id=$CLIENT_ID" \
  --data-urlencode "client_version=$CLIENT_VERSION" \
  --data-urlencode "client_secret=$CLIENT_SECRET" \
  --data-urlencode "grant_type=client_credentials" || true)
if [ "$code" != "200" ]; then
  echo "PhonePe rejected these credentials or is unreachable (HTTP $code). Nothing was changed."
  echo "Check that the keys belong to the $PP_ENV environment."
  exit 1
fi
echo "Credentials accepted by PhonePe ($PP_ENV)."

cp -p .env ".env.bak-$(date +%Y%m%d%H%M%S)"
sed -i -E '/^(PAYMENT_GATEWAY|PHONEPE_CLIENT_ID|PHONEPE_CLIENT_SECRET|PHONEPE_CLIENT_VERSION|PHONEPE_ENV)=/d' .env
{
  echo "PAYMENT_GATEWAY=phonepe"
  echo "PHONEPE_CLIENT_ID=$CLIENT_ID"
  echo "PHONEPE_CLIENT_SECRET=$CLIENT_SECRET"
  echo "PHONEPE_CLIENT_VERSION=$CLIENT_VERSION"
  echo "PHONEPE_ENV=$PP_ENV"
} >> .env
chmod 600 .env
echo "Saved to .env (backup kept)."

docker compose up -d backend worker
if [ "$PP_ENV" = sandbox ]; then
  echo "TEST MODE: pay with card 4208 5851 9011 6667, expiry 06/27, CVV 508, OTP 123456 and choose Success."
else
  echo "LIVE MODE: payments are real money."
fi
