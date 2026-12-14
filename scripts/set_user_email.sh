#!/usr/bin/env bash
# Show the app's user accounts and set the registered email of one of them
# (needed for "Forgot password?" - only a registered email receives a link).
# Usage: scripts/set_user_email.sh        (A1)
#        scripts/set_user_email.sh a2     (A2)
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "a2" ]; then cd a2; fi

run() { docker compose exec -T backend python manage.py shell -c "$1" 2>&1 | grep -vE "Warning|objects imported"; }

echo "Accounts in $(pwd):"
run "from django.contrib.auth import get_user_model as g
for u in g().objects.order_by('username'): print(' -', u.username, '| email:', u.email or '(none)', '| active' if u.is_active else '| INACTIVE')"

read -r -p "Username to set the email for: " UNAME
read -r -p "Email address for $UNAME: " UEMAIL
case "$UEMAIL" in *@*.*) ;; *) echo "That is not an email address."; exit 1;; esac

run "from django.contrib.auth import get_user_model as g
u=g().objects.get(username='''$UNAME''')
u.email='''$UEMAIL'''.strip()
u.save(update_fields=['email'])
print('Saved: $UNAME now has email', u.email)"
