#!/usr/bin/env bash
# Configure outgoing email (password reset, staff invitations) for the A1 backend.
# Asks for a Gmail address and its App Password (hidden input), writes them to
# .env (keeps a backup), restarts backend + worker and sends a test email.
# Usage: scripts/setup_email.sh        (A1 stack, repo root)
#        scripts/setup_email.sh a2     (A2 stack, a2/ folder)
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "a2" ]; then cd a2; fi
echo "Configuring email for the stack in: $(pwd)"

[ -f .env ] || { echo ".env not found in $(pwd)"; exit 1; }

echo "Gmail needs an App Password: myaccount.google.com -> Security ->"
echo "2-Step Verification (on) -> App passwords -> create one (16 letters)."
echo
read -r -p "Gmail address to send from: " EMAIL_USER
read -r -s -p "App Password (hidden, spaces are removed): " EMAIL_PASS; echo
EMAIL_PASS=${EMAIL_PASS// /}
case "$EMAIL_USER" in *@*) ;; *) echo "That is not an email address."; exit 1;; esac
[ ${#EMAIL_PASS} -eq 16 ] || { echo "App Password must be 16 letters (got ${#EMAIL_PASS})."; exit 1; }

cp -p .env ".env.bak-$(date +%Y%m%d%H%M%S)"
# Remove any previous mail lines, then append the new ones.
sed -i -E '/^(EMAIL_HOST|EMAIL_PORT|EMAIL_USE_TLS|EMAIL_HOST_USER|EMAIL_HOST_PASSWORD|DEFAULT_FROM_EMAIL)=/d' .env
{
  echo "EMAIL_HOST=smtp.gmail.com"
  echo "EMAIL_PORT=587"
  echo "EMAIL_USE_TLS=true"
  echo "EMAIL_HOST_USER=$EMAIL_USER"
  echo "EMAIL_HOST_PASSWORD=$EMAIL_PASS"
  echo "DEFAULT_FROM_EMAIL=$EMAIL_USER"
} >> .env
chmod 600 .env
echo "Saved mail settings to .env (backup kept)."

docker compose up -d backend worker
echo "Waiting for backend ..."
for _ in $(seq 1 30); do
  docker compose ps backend --format '{{.Status}}' | grep -q healthy && break
  sleep 2
done

echo "Sending a test email to $EMAIL_USER ..."
docker compose exec -T backend python manage.py shell -c "
from django.conf import settings
from django.core.mail import send_mail
send_mail('Qiosk test email', 'Email from the A1 private cloud works.', settings.DEFAULT_FROM_EMAIL, ['$EMAIL_USER'])
print('TEST EMAIL SENT - check the inbox (and spam).')
" 2>&1 | grep -vE "Warning|objects imported" | tail -3
